"""
MCP (Model Context Protocol) Integration
========================================

Provides endpoints for:
1. Registering MCP servers (tool providers)
2. Discovering available tools
3. Proxying tool invocations with DLP scanning
4. Audit logging for all tool calls

Implements: https://modelcontextprotocol.io/

SECURITY CRITICAL:
- All tool inputs are DLP scanned
- All tool outputs are DLP scanned
- RBAC enforcement on tool access
- Full audit trail

"""

import json
import time
import hashlib
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Tuple
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import httpx
import structlog

from core import SUPABASE_KEY
from core import log, resources, SUPABASE_URL, DLP_PATTERNS
from dependencies import get_supabase_headers, load_org_privacy_mode, require_org_admin
from security_utils import log_error_safe
from core.audit import log_admin_event
from core.redaction import WITHHELD, redact_value
from core.tool_call_log import finish_tool_call_log, kept_parameters, write_tool_call_log
from core.tool_approval import (RequestTooLarge, approval_view, canonical_request, request_body, shown,
                                shown_in_slack)
from core.control import ControlUnavailable, canonical_uuid, check_execution_allowed
from core.outbound_url import OutboundURLRefused, check_outbound_url, joined
from core.notify_channels import SLACK_PREFIX
from routes.proxy import STOPPED_SESSION_HINT, AgentContextRefused, resolve_agent_context
import re

# ============================================================================
# ROUTER SETUP
# ============================================================================

router = APIRouter(prefix="/v1/mcp", tags=["mcp"])


# ============================================================================
# PYDANTIC MODELS
# ============================================================================

class MCPServerRegistration(BaseModel):
    """Register an MCP server with Oxy."""
    name: str = Field(..., min_length=1, max_length=100, description="Server display name")
    description: str = Field(..., min_length=10, max_length=500, description="What this server does")
    server_url: str = Field(..., description="MCP server endpoint (e.g., http://localhost:3001)")
    protocol_version: str = Field(default="1.0", description="MCP protocol version")
    requires_approval: bool = Field(default=False, description="Require human approval for tool calls")
    risk_level: str = Field(default="low", pattern="^(low|medium|high|critical)$")
    allowed_agents: Optional[List[str]] = Field(default=None, description="Agent IDs that can use this server")


class MCPServerUpdate(BaseModel):
    """Update MCP server configuration."""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = Field(None, min_length=10, max_length=500)
    requires_approval: Optional[bool] = None
    risk_level: Optional[str] = Field(None, pattern="^(low|medium|high|critical)$")
    allowed_agents: Optional[List[str]] = None
    is_active: Optional[bool] = None


class ToolInvocation(BaseModel):
    """Invoke a tool through Oxy proxy."""
    tool_name: str = Field(..., description="Name of the tool to invoke")
    parameters: Dict[str, Any] = Field(default_factory=dict, description="Tool parameters")
    agent_session_id: Optional[str] = Field(None, description="Agent session for tracking")
    timeout: int = Field(default=30, ge=1, le=300, description="Timeout in seconds")


class ToolPermission(BaseModel):
    """Set permissions for a tool."""
    tool_id: str = Field(..., description="Tool UUID")
    allowed_roles: List[str] = Field(default=["owner", "admin", "developer"])
    allowed_agents: Optional[List[str]] = Field(None, description="Specific agent IDs")
    requires_approval: bool = Field(default=False)
    max_calls_per_minute: int = Field(default=60, ge=1, le=1000)


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

async def get_user_and_org_from_jwt(request: Request) -> Dict[str, str]:
    """
    Extract user_id and organization_id from JWT token.
    
    For MCP routes, we use JWT auth (not API key).
    """
    # Get Authorization header
    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid authorization header")
    
    token = auth_header.replace("Bearer ", "").strip()
    
    # Verify with Supabase
    try:
        res = await resources.http_client.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={
                "Authorization": f"Bearer {token}",
                "apikey": SUPABASE_KEY
            },
            timeout=5.0
        )
        
        if res.status_code != 200:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        
        user_data = res.json()
        user_id = user_data.get("id")
        
        if not user_id:
            raise HTTPException(status_code=401, detail="User ID not found in token")
        
        # Get user's organization
        org_res = await resources.http_client.get(
            f"{SUPABASE_URL}/rest/v1/organization_members",
            params={
                "select": "organization_id",
                "user_id": f"eq.{user_id}",
                "status": "eq.active",
                "limit": "1"
            },
            headers=get_supabase_headers(),
            timeout=5.0
        )
        
        if org_res.status_code != 200 or not org_res.json():
            raise HTTPException(status_code=403, detail="User not in any organization")
        
        organization_id = org_res.json()[0]["organization_id"]
        
        return {
            "user_id": user_id,
            "organization_id": organization_id
        }
        
    except HTTPException:
        raise
    except Exception as e:
        log.error("jwt_verification_failed", error=str(e)[:200])
        raise HTTPException(status_code=401, detail="Authentication failed")


def scan_for_secrets(content: str) -> Dict[str, Any]:
    """
    DLP scan content for secrets.
    
    Reused from proxy.py pattern.
    """
    threat_detected = False
    threat_types = []
    threat_count = 0
    
    for pattern_name, pattern_regex in DLP_PATTERNS.items():
        try:
            matches = re.findall(pattern_regex, content, re.IGNORECASE)
            if matches:
                threat_detected = True
                threat_types.append(pattern_name)
                threat_count += len(matches)
        except re.error:
            pass
    
    return {
        "threat_detected": threat_detected,
        "threat_type": threat_types[0] if threat_types else "none",
        "threat_count": threat_count,
        "details": threat_types
    }


def redact_secrets(content: str) -> str:
    """Redact detected secrets from content."""
    redacted = content
    for pattern_name, pattern_regex in DLP_PATTERNS.items():
        try:
            redacted = re.sub(
                pattern_regex, 
                f"[REDACTED_{pattern_name.upper()}]", 
                redacted, 
                flags=re.IGNORECASE
            )
        except re.error:
            pass
    return redacted


async def send_approval_notification(
    organization_id: str,
    approval_id: str,
    tool_name: str,
    risk_level: str
):
    """
    Send notification to org admins about pending tool approval.
    
    Channels:
    1. In-app notification (always)
    2. Slack webhook (if configured)
    3. Email (if configured)
    """
    try:
        # The tool's server chose its name: a person reads it written as the call is.
        name = shown(tool_name)
        # 1. Create in-app notification
        await resources.supabase.table("notifications").insert({
            "organization_id": organization_id,
            "type": "tool_approval_required",
            "title": f"🛡️ Tool Approval Required: {name}",
            "message": f"A {risk_level}-risk tool '{name}' needs approval before execution.",
            "action_url": f"/dashboard/approvals/{approval_id}",
            "priority": "high" if risk_level in ["high", "critical"] else "medium",
            "metadata": {
                "approval_id": approval_id,
                "tool_name": name,
                "risk_level": risk_level
            }
        }).execute()

        # 2. Send Slack notification (if webhook configured)
        slack_webhook = await _get_org_setting(organization_id, "slack_webhook_url")
        # Only Slack's own webhook host, as for the alert channels: this URL is
        # typed in by the organization, and the engine posts from inside the stack.
        if slack_webhook and slack_webhook.startswith(SLACK_PREFIX):
            async with httpx.AsyncClient() as client:
                await client.post(slack_webhook, json={
                    "text": f"🛡️ *Tool Approval Required*\n"
                           f"Tool: `{shown_in_slack(tool_name)}` ({risk_level} risk)\n"
                           f"<{resources.app_url}/dashboard/approvals/{approval_id}|Review Request>"
                }, timeout=5.0)
        
        log.info("approval_notification_sent",
                organization_id=organization_id,
                approval_id=approval_id,
                tool_name=tool_name)
                
    except Exception as e:
        log.error("approval_notification_failed",
                 error=str(e)[:200],
                 approval_id=approval_id)


async def _get_org_setting(organization_id: str, setting_key: str) -> Optional[str]:
    """Get organization setting value."""
    try:
        result = await resources.supabase.table("organization_settings").select(
            "value"
        ).eq("organization_id", organization_id).eq(
            "key", setting_key
        ).single().execute()
        return result.data.get("value") if result.data else None
    except Exception:
        return None


async def log_tool_call(
    organization_id: str,
    session_id: Optional[str],
    tool_name: str,
    tool_id: Optional[str],
    input_parameters: Dict,
    output_result: Any,
    threat_detected: bool = False,
    threat_type: Optional[str] = None,
    was_blocked: bool = False,
    was_redacted: bool = False,
    duration_ms: Optional[int] = None,
    status: str = "success",
    error_message: Optional[str] = None
):
    """Log tool call for audit trail (core/tool_call_log)."""
    try:
        await write_tool_call_log(
            privacy_mode=await load_org_privacy_mode(organization_id),
            parameters=input_parameters,
            result=output_result if not was_redacted else {"redacted": True},
            redact=redact_secrets,
            organization_id=organization_id,
            agent_session_id=session_id,
            tool_name=tool_name,
            tool_id=tool_id,
            threat_detected=threat_detected,
            threat_type=threat_type,
            was_blocked=was_blocked,
            was_redacted=was_redacted,
            duration_ms=duration_ms,
            status=status,
            error_message=error_message,
            completed_at="now()" if status != "pending" else None,
        )
    except Exception as e:
        log_error_safe(log, "log_tool_call_failed", e, tool_name=tool_name)


# ============================================================================
# WHICH TOOLS, AND WHAT STOPS A CALL
# ============================================================================

def _visible_to(organization_id: str) -> str:
    """The tools an organization may see and call: its own, and the platform's (public, with
    no organization). A tool another organization marked public is not one of them."""
    return f"organization_id.eq.{organization_id},and(is_public.is.true,organization_id.is.null)"


class ToolCallRefused(HTTPException):
    """A tool call that must not leave the engine."""


async def _check_agent_session(session_id: Optional[str], organization_id: str) -> Dict:
    """The gateway's own check of an agent session (routes/proxy.py): it belongs to the
    organization and is not killed. When neither Redis nor the database can say, the call
    is refused. A call that names no session is not checked. Returns the session's id and
    its agent's, each None for a call without a session."""
    if not session_id:
        return {"session_id": None, "agent_id": None}
    try:
        return await resolve_agent_context({"x-oxy-session-id": session_id}, organization_id)
    except AgentContextRefused as e:
        message = "agent_session_id must be a UUID." if e.code == "invalid_agent_header" else e.message
        detail = {"code": e.code, "message": message}
        if e.hint:
            detail["hint"] = e.hint
        raise ToolCallRefused(status_code=e.status_code, detail=detail)
    except ControlUnavailable:
        raise ToolCallRefused(status_code=503, detail={
            "code": "kill_switch_unavailable",
            "message": "The kill switch cannot be checked right now; the call is refused."})


async def _check_not_paused(organization_id: str, agent_id: Optional[str]) -> None:
    """The gateway's own check of a pause (core/control.py): the organization, and the
    agent of the call's session."""
    control = await check_execution_allowed(org_id=organization_id, agent_id=agent_id)
    if not control["allowed"]:
        raise ToolCallRefused(status_code=control["status_code"], detail={
            "code": control["code"], "message": control["message"]})


async def _server_settings(tool: Dict) -> Dict[str, bool]:
    """The MCP server's approval requirement and its switch, read at the time of the call.
    A server that is missing, or belongs to another organization than its tool, counts as
    disabled; one that cannot be read refuses the call."""
    if not tool.get("mcp_server_id"):
        return {"requires_approval": False, "is_active": True}
    try:
        result = await resources.supabase.table("mcp_servers").select(
            "organization_id, requires_approval, is_active"
        ).eq("id", tool["mcp_server_id"]).limit(1).execute()
    except Exception as e:
        log.error("mcp_server_lookup_failed", tool_id=tool["id"], error=str(e)[:200])
        raise ToolCallRefused(status_code=503, detail="The tool's MCP server cannot be checked; the call is refused.")
    server = result.data[0] if result.data else None
    if not server or str(server.get("organization_id")) != str(tool.get("organization_id")):
        return {"requires_approval": True, "is_active": False}
    return {"requires_approval": bool(server.get("requires_approval")), "is_active": server.get("is_active") is True}


async def _log_refused_call(refusal: HTTPException, organization_id: str, own_session_id: Optional[str],
                            tool: Dict, parameters: Dict) -> None:
    """The audit row of a refused call, written before the refusal is raised (FastAPI drops a
    background task when the route raises). own_session_id is the call's session only when it
    is known to be the organization's: another tenant's id is never written down."""
    detail = refusal.detail if isinstance(refusal.detail, dict) else {"message": refusal.detail}
    await log_tool_call(
        organization_id=organization_id,
        session_id=own_session_id,
        tool_name=tool["name"],
        tool_id=tool["id"],
        input_parameters=parameters,
        output_result=None,
        was_blocked=True,
        status="blocked",
        error_message=str(detail.get("message"))[:200],
    )


# ============================================================================
# WHO DECIDES, AND A CALL THAT WAITS FOR THEM
# ============================================================================

async def get_person_from_jwt(request: Request) -> str:
    """The signed-in person behind a request: the user id of a verified session token. An Oxy
    API key, the anon key and the service key are not a person's session and are refused.
    No organization is chosen here: the role is read for the organization of each request."""
    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid authorization header")
    token = auth_header.replace("Bearer ", "").strip()
    try:
        res = await resources.http_client.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={"Authorization": f"Bearer {token}", "apikey": SUPABASE_KEY},
            timeout=5.0,
        )
        user = res.json() if res.status_code == 200 else None
    except Exception as e:
        log_error_safe(log, "jwt_verification_failed", e)
        raise HTTPException(status_code=401, detail="Authentication failed")
    if not user or not user.get("id") or user.get("role") not in (None, "authenticated"):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user["id"]


async def _record_requirement_change(auth: Dict, table: str, row_id: str, after: Optional[bool]) -> None:
    """Who changed an approval requirement through this API. The database's trigger records
    every change, but sees only the engine's service key for one made here."""
    await log_admin_event(
        organization_id=auth["organization_id"],
        event_type="approval_requirement_changed",
        actor_id=auth["user_id"],
        actor_type="user",
        metadata={"table": table, "id": row_id, "after": after, "via": "api"},
    )


async def _org_roles(user_id: str) -> Dict[str, str]:
    """The person's role in each organization they are an active member of."""
    try:
        result = await resources.supabase.table("organization_members").select(
            "organization_id, role"
        ).eq("user_id", user_id).eq("status", "active").execute()
    except Exception as e:
        log_error_safe(log, "org_role_lookup_failed", e)
        raise HTTPException(status_code=503, detail="Could not check the caller's role")
    return {str(row["organization_id"]): row["role"] for row in result.data or []}


# Said to the caller and written to the row. Which address, and why, stays in the server's log.
_ADDRESS_REFUSED = "The tool's MCP server address is not allowed"


def _failure_message(error: Exception, tool: Dict, tool_name: str, timeout: int) -> str:
    """Why a sent call failed, for the caller and the audit row. The row is written in every
    privacy mode: it gets no server address, and no secret an error's text carries."""
    if isinstance(error, httpx.ConnectError):
        log.error("tool_invocation_connect_failed", tool_name=tool_name, mcp_url=tool["mcp_server_url"])
        return "Cannot connect to the tool's MCP server"
    if isinstance(error, httpx.TimeoutException):
        log.error("tool_invocation_timeout", tool_name=tool_name)
        return f"Tool execution timed out after {timeout}s"
    cleaned = redact_value(str(error))
    message = cleaned[:200] if isinstance(cleaned, str) else "the error's text is withheld"
    if isinstance(error, httpx.HTTPStatusError):
        log.error("tool_invocation_http_error", tool_name=tool_name, error=message)
    else:
        log.error("tool_invocation_failed", tool_name=tool_name, error=message)
    return message


def _scan_output(output: Any, status: str, tool_name: str) -> Tuple[Any, List[str], bool]:
    """(output, threats, was_redacted): secrets in a tool's answer are redacted."""
    if not output or status != "success":
        return output, [], False
    threats: List[str] = []
    try:
        scan = scan_for_secrets(output if isinstance(output, str) else json.dumps(output))
        if not scan["threat_detected"]:
            return output, [], False
        threats = scan["details"]
        log.warning("dlp_tool_output_threat", tool_name=tool_name, threats=threats)
        return redact_value(output), threats, True
    except Exception as e:
        # The tool has run. An answer that cannot be searched is not returned, and the call
        # is logged like any other.
        log.error("dlp_tool_output_unsearchable", tool_name=tool_name, error=type(e).__name__)
        return dict(WITHHELD), threats, True


# What the database's answer to a claim means for a call that is not sent.
_CLAIM_REFUSALS = {
    "rejected": (403, "approval_rejected", "A person rejected this exact call."),
    "too_many_pending": (429, "too_many_pending_approvals", "This session already has 20 calls waiting for a person."),
    "session_killed": (410, "session_terminated", "This agent session has been terminated.", STOPPED_SESSION_HINT),
    "session_ended": (409, "session_not_live", "This agent session has ended."),
    "session_unknown": (403, "session_not_in_organization", "This session does not belong to the organization."),
}


async def _invoke_held(
    invocation: "ToolInvocation", tool: Dict, session_id: Optional[str], organization_id: str,
    user_id: str, bt: BackgroundTasks, started_at: float,
):
    """A call that needs a person: queued, held, refused, or released to run once."""

    async def refuse(status_code: int, code: str, message: str, hint: Optional[str] = None):
        detail = {"code": code, "message": message}
        if hint:
            detail["hint"] = hint
        refusal = ToolCallRefused(status_code=status_code, detail=detail)
        await _log_refused_call(refusal, organization_id, session_id, tool, invocation.parameters)
        raise refusal

    if not session_id:
        await refuse(403, "approval_needs_session",
                     "A call that needs approval has to name an agent session (agent_session_id).")
    if tool["tool_type"] != "mcp":
        await refuse(501, "tool_type_not_executable", "Only MCP tools can be run.")
    try:
        stored = canonical_request(
            organization_id=organization_id, tool_id=tool["id"], destination=tool["mcp_server_url"],
            tool_name=invocation.tool_name, parameters=invocation.parameters,
            agent_session_id=session_id, requested_by=user_id,
        )
    except RequestTooLarge:
        await refuse(413, "call_too_large",
                     "The call is larger than 64 KB: the person who decides has to be able to read all of it.")
    except ValueError:
        await refuse(400, "call_not_representable",
                     "The parameters hold a value JSON cannot carry (NaN, infinity or a lone surrogate).")

    # The address is checked before the approval is spent: a refused one spends nothing.
    try:
        pinned = await check_outbound_url(tool["mcp_server_url"])
    except OutboundURLRefused as e:
        log.warning("tool_invocation_url_refused", tool_name=invocation.tool_name, reason=str(e))
        await refuse(502, "server_url_refused", _ADDRESS_REFUSED)
    # The last checks before the release: a kill or a pause may have landed meanwhile. The
    # release checks the session again, in the transaction that spends the approval.
    try:
        agent = await _check_agent_session(session_id, organization_id)
        await _check_not_paused(organization_id, agent["agent_id"])
    except ToolCallRefused as refusal:
        await _log_refused_call(refusal, organization_id, session_id, tool, invocation.parameters)
        raise

    privacy_mode = await load_org_privacy_mode(organization_id)
    try:
        claim = (await resources.supabase.rpc("fn_claim_tool_approval", {
            "p_organization_id": organization_id,
            "p_session_id": session_id,
            "p_requested_by": user_id,
            "p_tool_id": tool["id"],
            "p_tool_name": invocation.tool_name,
            "p_risk_level": tool.get("risk_level"),
            "p_request": stored,
            "p_log_parameters": kept_parameters(privacy_mode, invocation.parameters, redact_secrets),
        })).data or {}
    except Exception as e:
        log_error_safe(log, "tool_approval_claim_failed", e, tool_name=invocation.tool_name)
        raise HTTPException(status_code=503, detail={
            "code": "approval_unavailable",
            "message": "The approval cannot be checked right now; the call is not sent."})

    outcome = claim.get("outcome")
    if outcome in ("created", "pending"):
        if outcome == "created":
            log.info("tool_approval_requested", tool_name=invocation.tool_name,
                     approval_id=claim["approval_id"], organization_id=organization_id)
            bt.add_task(
                send_approval_notification,
                organization_id=organization_id,
                approval_id=claim["approval_id"],
                tool_name=invocation.tool_name,
                risk_level=tool["risk_level"],
            )
        # Returned, not raised: FastAPI drops the notification's task when the route raises.
        return JSONResponse(status_code=202, content={"detail": {
            "status": "approval_required" if outcome == "created" else "pending_approval",
            "approval_id": claim["approval_id"],
            "tool_name": invocation.tool_name,
            "message": "This call needs a person's approval. It has not run.",
            "hint": "Poll GET /v1/mcp/approvals/{id}. Once approved, send the same request again within 10 minutes.",
            "retry_after": 30,
        }})
    if outcome in _CLAIM_REFUSALS:
        await refuse(*_CLAIM_REFUSALS[outcome])
    if outcome != "release":
        log.error("tool_approval_claim_unknown", outcome=str(outcome)[:40])
        raise HTTPException(status_code=503, detail={
            "code": "approval_unavailable",
            "message": "The approval cannot be checked right now; the call is not sent."})

    # The approval is spent and the audit row written. Send what was stored, and nothing else.
    approval_id, log_id = claim["approval_id"], claim["log_id"]
    output, error_message, status = None, None, "success"
    try:
        async with httpx.AsyncClient() as client:
            url, kwargs = joined(pinned, "/mcp/call")
            kwargs["headers"]["Content-Type"] = "application/json"
            response = await client.post(
                url, content=request_body(claim["request"]), timeout=invocation.timeout, **kwargs
            )
            if response.status_code != 200:
                raise httpx.HTTPStatusError(
                    f"MCP server returned {response.status_code}", request=response.request, response=response
                )
            output = response.json()
    except Exception as e:
        status, error_message = "failed", _failure_message(e, tool, invocation.tool_name, invocation.timeout)

    duration_ms = int((time.time() - started_at) * 1000)
    output, output_threats, was_redacted = _scan_output(output, status, invocation.tool_name)
    # Both writes are awaited: the route raises for a failed call. A row left "running" means
    # the call was sent and its outcome was not recorded.
    try:
        await finish_tool_call_log(
            log_id, privacy_mode=privacy_mode,
            result=output if not was_redacted else {"redacted": True}, redact=redact_secrets,
            status=status, duration_ms=duration_ms, error_message=error_message,
            threat_detected=bool(output_threats), threat_type=output_threats[0] if output_threats else None,
            was_redacted=was_redacted, completed_at="now()",
        )
    except Exception as e:
        log_error_safe(log, "tool_call_log_outcome_failed", e, tool_name=invocation.tool_name)
    try:
        await resources.supabase.table("tool_approvals").update({"outcome": status}).eq("id", approval_id).execute()
    except Exception as e:
        log_error_safe(log, "tool_approval_outcome_failed", e, tool_name=invocation.tool_name)

    log.info("tool_invocation_complete", tool_name=invocation.tool_name, status=status,
             duration_ms=duration_ms, was_redacted=was_redacted, approval_id=approval_id)
    if status == "failed":
        raise HTTPException(
            status_code=502,
            detail=f"{error_message}. The approval is spent and the tool may have acted: a retry needs a new one.",
        )
    return {
        "success": True,
        "output": output,
        "metadata": {
            "tool_name": invocation.tool_name,
            "tool_id": tool["id"],
            "approval_id": approval_id,
            "duration_ms": duration_ms,
            "was_redacted": was_redacted,
            "threats_detected": output_threats if output_threats else None,
        },
    }


# ============================================================================
# MCP SERVER MANAGEMENT ENDPOINTS
# ============================================================================

@router.post("/servers")
async def register_mcp_server(
    registration: MCPServerRegistration,
    bt: BackgroundTasks,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """
    Register an MCP server for this organization.
    
    Oxy will:
    1. Validate server connectivity
    2. Fetch available tools via MCP protocol
    3. Store server and tools in registry
    4. Enable routing
    
    Security:
    - Only org admins/owners can register servers
    - Server URL is validated
    - Tools are audited
    """
    organization_id = auth["organization_id"]
    user_id = auth["user_id"]
    await require_org_admin(auth)
    
    log.info("mcp_server_registration_start", 
             organization_id=organization_id,
             server_url=registration.server_url)
    
    # The engine fetches this URL from inside the stack: only a public address,
    # or one the operator named in MCP_ALLOWED_HOSTS (core/outbound_url.py).
    try:
        pinned = await check_outbound_url(registration.server_url)
    except OutboundURLRefused as e:
        log.warning("mcp_server_url_refused", organization_id=organization_id, reason=str(e))
        raise HTTPException(status_code=400, detail="MCP server URL not allowed: %s" % e.told)
    
    # Validate MCP server is reachable
    try:
        async with httpx.AsyncClient() as client:
            # Try MCP discovery endpoint
            url, kwargs = joined(pinned, "/mcp/tools")
            kwargs["headers"]["Accept"] = "application/json"
            response = await client.get(url, timeout=10.0, **kwargs)
            
            if response.status_code == 404:
                # Try alternative endpoint
                url, kwargs = joined(pinned, "/.well-known/mcp.json")
                response = await client.get(url, timeout=10.0, **kwargs)
            
            if response.status_code != 200:
                raise HTTPException(
                    status_code=400,
                    detail=f"MCP server returned {response.status_code}. Is it running?"
                )
            
            mcp_manifest = response.json()
            
    except httpx.ConnectError:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot connect to MCP server at {registration.server_url}"
        )
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=400,
            detail=f"MCP server at {registration.server_url} timed out"
        )
    except Exception as e:
        log.error("mcp_discovery_failed", error=str(e)[:200])
        raise HTTPException(
            status_code=400,
            detail=f"Failed to discover MCP server: {str(e)[:100]}"
        )
    
    # Extract tools from manifest
    tools = mcp_manifest.get("tools", [])
    
    # Insert server record
    server_id = None
    try:
        server_result = await resources.supabase.table("mcp_servers").insert({
            "organization_id": organization_id,
            "name": registration.name,
            "description": registration.description,
            "server_url": registration.server_url,
            "protocol_version": registration.protocol_version,
            "requires_approval": registration.requires_approval,
            "risk_level": registration.risk_level,
            "allowed_agents": registration.allowed_agents,
            "registered_by": user_id,
            "is_active": True,
            "tools_count": len(tools)
        }).execute()
        
        if server_result.data:
            server_id = server_result.data[0]["id"]
            
    except Exception as e:
        log.error("mcp_server_insert_failed", error=str(e)[:200])
        raise HTTPException(
            status_code=500,
            detail="Failed to register MCP server"
        )
    
    # Insert tools
    tools_inserted = 0
    for tool in tools:
        try:
            await resources.supabase.table("tools").insert({
                "organization_id": organization_id,
                "name": tool.get("name", "unknown"),
                "description": tool.get("description", ""),
                "tool_type": "mcp",
                "mcp_server_url": registration.server_url,
                "mcp_server_id": server_id,
                "mcp_protocol_version": registration.protocol_version,
                "parameters_schema": tool.get("inputSchema", {}),
                "requires_approval": registration.requires_approval,
                "risk_level": registration.risk_level,
                "author_user_id": user_id,
                "is_public": False
            }).execute()
            tools_inserted += 1
        except Exception as e:
            log.warning("mcp_tool_insert_failed", 
                       tool_name=tool.get("name"),
                       error=str(e)[:100])
    
    log.info("mcp_server_registered",
             organization_id=organization_id,
             server_id=server_id,
             server_url=registration.server_url,
             tools_count=tools_inserted)
    
    return {
        "success": True,
        "server_id": server_id,
        "server_url": registration.server_url,
        "tools_registered": tools_inserted,
        "tools": [t.get("name") for t in tools]
    }


@router.get("/servers")
async def list_mcp_servers(
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """
    List all registered MCP servers for this organization.
    """
    organization_id = auth["organization_id"]
    
    result = await resources.supabase.table("mcp_servers").select(
        "id, name, description, server_url, protocol_version, "
        "requires_approval, risk_level, is_active, tools_count, created_at"
    ).eq("organization_id", organization_id).execute()
    
    return {"servers": result.data or []}


@router.get("/servers/{server_id}")
async def get_mcp_server(
    server_id: str,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """Get details of a specific MCP server."""
    organization_id = auth["organization_id"]
    
    result = await resources.supabase.table("mcp_servers").select("*").eq(
        "id", server_id
    ).eq("organization_id", organization_id).single().execute()
    
    if not result.data:
        raise HTTPException(status_code=404, detail="MCP server not found")
    
    # Get associated tools
    tools_result = await resources.supabase.table("tools").select(
        "id, name, description, risk_level, usage_count"
    ).eq("mcp_server_id", server_id).execute()
    
    return {
        "server": result.data,
        "tools": tools_result.data or []
    }


@router.patch("/servers/{server_id}")
async def update_mcp_server(
    server_id: str,
    update: MCPServerUpdate,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """Update MCP server configuration."""
    organization_id = auth["organization_id"]
    await require_org_admin(auth)
    
    # Build update dict (only non-None fields)
    update_dict = {k: v for k, v in update.dict().items() if v is not None}
    
    if not update_dict:
        raise HTTPException(status_code=400, detail="No fields to update")
    
    result = await resources.supabase.table("mcp_servers").update(
        update_dict
    ).eq("id", server_id).eq("organization_id", organization_id).execute()

    if not result.data:
        raise HTTPException(status_code=404, detail="MCP server not found")

    if "requires_approval" in update_dict:
        await _record_requirement_change(auth, "mcp_servers", server_id, update_dict["requires_approval"])

    return {"success": True, "server": result.data[0]}


@router.delete("/servers/{server_id}")
async def delete_mcp_server(
    server_id: str,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """
    Delete an MCP server and all its tools.
    
    CAUTION: This is irreversible. All tool call logs are preserved.
    """
    organization_id = auth["organization_id"]
    await require_org_admin(auth)
    
    # The server must be this organization's before its tools are touched
    # (they used to be deleted by server id alone).
    owned = await resources.supabase.table("mcp_servers").select("id, requires_approval").eq(
        "id", server_id
    ).eq("organization_id", organization_id).execute()
    if not owned.data:
        raise HTTPException(status_code=404, detail="MCP server not found")
    held_tools = await resources.supabase.table("tools").select("id").eq(
        "mcp_server_id", server_id
    ).eq("requires_approval", True).execute()
    required_approval = bool(owned.data[0].get("requires_approval") or held_tools.data)

    # Delete associated tools first
    await resources.supabase.table("tools").delete().eq(
        "mcp_server_id", server_id
    ).execute()
    
    # Delete server
    result = await resources.supabase.table("mcp_servers").delete().eq(
        "id", server_id
    ).eq("organization_id", organization_id).execute()
    
    if not result.data:
        raise HTTPException(status_code=404, detail="MCP server not found")
    
    log.info("mcp_server_deleted", server_id=server_id, organization_id=organization_id)
    if required_approval:
        await _record_requirement_change(auth, "mcp_servers", server_id, None)

    return {"success": True, "deleted_server_id": server_id}


# ============================================================================
# TOOL DISCOVERY ENDPOINTS
# ============================================================================

@router.get("/tools")
async def list_available_tools(
    auth: Dict = Depends(get_user_and_org_from_jwt),
    include_public: bool = True
):
    """
    List all tools available to this organization.

    Includes:
    - Organization-specific MCP tools
    - Platform tools, public and with no organization (if include_public=True);
      an organization's own tool replaces a platform tool of the same name
    """
    organization_id = auth["organization_id"]

    fields = ("id, organization_id, name, description, tool_type, risk_level, "
              "requires_approval, usage_count, is_public, mcp_server_url")
    if include_public:
        result = await resources.supabase.table("tools").select(fields).or_(
            _visible_to(organization_id)
        ).execute()
    else:
        result = await resources.supabase.table("tools").select(fields).eq(
            "organization_id", organization_id
        ).execute()

    rows = result.data or []
    own = {r["name"] for r in rows if str(r.get("organization_id")) == str(organization_id)}
    tools = [{k: v for k, v in r.items() if k != "organization_id"} for r in rows
             if str(r.get("organization_id")) == str(organization_id) or r["name"] not in own]

    return {"tools": tools, "count": len(tools)}


@router.get("/tools/{tool_id}")
async def get_tool_details(
    tool_id: str,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """Get detailed information about a specific tool."""
    organization_id = auth["organization_id"]
    
    result = await resources.supabase.table("tools").select("*").eq(
        "id", tool_id
    ).or_(
        _visible_to(organization_id)
    ).single().execute()
    
    if not result.data:
        raise HTTPException(status_code=404, detail="Tool not found")
    
    return {"tool": result.data}


# ============================================================================
# TOOL INVOCATION
# ============================================================================

@router.post("/invoke")
async def invoke_tool(
    invocation: ToolInvocation,
    bt: BackgroundTasks,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """
    Invoke a tool through Oxy proxy.
    
    SECURITY PIPELINE:
    1. Validate tool exists and user has access
    2. DLP scan input parameters
    3. Check if approval required
    4. Execute tool call via MCP server
    5. DLP scan output
    6. Redact secrets if found
    7. Log everything for audit
    
    Returns:
    - Tool output (possibly redacted)
    - Execution metadata
    - Security warnings if any
    """
    organization_id = auth["organization_id"]
    user_id = auth["user_id"]
    session_id = invocation.agent_session_id or None

    started_at = time.time()
    
    log.info("tool_invocation_start",
             tool_name=invocation.tool_name,
             organization_id=organization_id,
             session_id=session_id)
    
    # 1. Fetch tool metadata: at most the organization's own and the platform's
    tool_result = await resources.supabase.table("tools").select("*").eq(
        "name", invocation.tool_name
    ).or_(
        _visible_to(organization_id)
    ).limit(2).execute()

    if not tool_result.data:
        raise HTTPException(
            status_code=404,
            detail=f"Tool not found: {invocation.tool_name}"
        )

    tool = next(
        (r for r in tool_result.data if str(r.get("organization_id")) == str(organization_id)),
        tool_result.data[0],
    )
    tool_id = tool["id"]

    # The agent session, a pause and the tool's MCP server can each refuse the call
    try:
        agent = await _check_agent_session(session_id, organization_id)
    except ToolCallRefused as refusal:
        # A terminated session (410) is the one refusal that proves the id is the organization's
        own = canonical_uuid(session_id) if refusal.status_code == 410 else None
        await _log_refused_call(refusal, organization_id, own, tool, invocation.parameters)
        raise
    session_id = agent["session_id"]
    try:
        await _check_not_paused(organization_id, agent["agent_id"])
        server = await _server_settings(tool)
        if not server["is_active"]:
            raise ToolCallRefused(status_code=403, detail="This tool's MCP server is disabled.")
    except ToolCallRefused as refusal:
        await _log_refused_call(refusal, organization_id, session_id, tool, invocation.parameters)
        raise

    needs_approval = bool(tool["requires_approval"] or server["requires_approval"])

    # 2. DLP scan input parameters
    input_scan = scan_for_secrets(json.dumps(invocation.parameters))

    if input_scan["threat_detected"]:
        log.warning("dlp_tool_input_threat",
                   tool_name=invocation.tool_name,
                   threats=input_scan["details"])

        # Blocked for a high-risk tool, and for any call that would wait for a person: the
        # approval queue keeps the whole call, so it takes no call that holds a secret.
        if needs_approval or tool["risk_level"] in ["high", "critical"]:
            # Awaited: FastAPI drops a background task when the route raises.
            await log_tool_call(
                organization_id=organization_id,
                session_id=session_id,
                tool_name=invocation.tool_name,
                tool_id=tool_id,
                input_parameters=invocation.parameters,
                output_result=None,
                threat_detected=True,
                threat_type=input_scan["threat_type"],
                was_blocked=True,
                status="blocked"
            )
            raise HTTPException(
                status_code=403,
                detail=f"Sensitive data detected in tool parameters: {input_scan['threat_type']}"
            )

    # 3. A call that needs a person
    if needs_approval:
        return await _invoke_held(invocation, tool, session_id, organization_id, user_id, bt, started_at)

    # 4. Execute tool call
    output = None
    error_message = None
    status = "success"
    
    try:
        if tool["tool_type"] == "mcp":
            mcp_url = tool["mcp_server_url"]
            # Checked again on every call: the stored URL may predate the check,
            # and what its name resolves to may have changed since registration.
            pinned = await check_outbound_url(mcp_url)
            
            async with httpx.AsyncClient() as client:
                url, kwargs = joined(pinned, "/mcp/call")
                kwargs["headers"]["Content-Type"] = "application/json"
                # The last checks before the call leaves: a kill or a pause may have
                # landed while the address was being resolved.
                agent = await _check_agent_session(session_id, organization_id)
                await _check_not_paused(organization_id, agent["agent_id"])
                response = await client.post(
                    url,
                    json={
                        "tool": invocation.tool_name,
                        "parameters": invocation.parameters
                    },
                    timeout=invocation.timeout,
                    **kwargs
                )
                
                if response.status_code != 200:
                    raise httpx.HTTPStatusError(
                        f"MCP server returned {response.status_code}",
                        request=response.request,
                        response=response
                    )
                
                output = response.json()
        
        elif tool["tool_type"] == "api":
            # Direct API tool (future)
            raise HTTPException(status_code=501, detail="API tools not yet implemented")
        
        elif tool["tool_type"] == "webhook":
            # Webhook tool (future)
            raise HTTPException(status_code=501, detail="Webhook tools not yet implemented")
        
        else:
            raise HTTPException(status_code=400, detail=f"Unknown tool type: {tool['tool_type']}")
            
    except ToolCallRefused as refusal:
        await _log_refused_call(refusal, organization_id, session_id, tool, invocation.parameters)
        raise

    except OutboundURLRefused as e:
        status = "failed"
        error_message = _ADDRESS_REFUSED
        log.warning("tool_invocation_url_refused", tool_name=invocation.tool_name, reason=str(e))
        
    except Exception as e:
        status = "failed"
        error_message = _failure_message(e, tool, invocation.tool_name, invocation.timeout)

    duration_ms = int((time.time() - started_at) * 1000)

    # 5. DLP scan output
    output, output_threats, was_redacted = _scan_output(output, status, invocation.tool_name)

    # 6. Increment usage count
    try:
        await resources.supabase.rpc("increment_tool_usage", {"p_tool_id": tool_id})
    except Exception:
        pass  # Non-critical
    
    # 7. Log tool call
    # Awaited, before the answer is built: a call that ran must not lose its row to an answer
    # that cannot be sent, and a failed call raises below, where FastAPI would drop a
    # background task with it.
    await log_tool_call(
        organization_id=organization_id,
        session_id=session_id,
        tool_name=invocation.tool_name,
        tool_id=tool_id,
        input_parameters=invocation.parameters,
        output_result=output,
        threat_detected=input_scan["threat_detected"] or bool(output_threats),
        threat_type=input_scan["threat_type"] if input_scan["threat_detected"] else (
            output_threats[0] if output_threats else None
        ),
        was_blocked=False,
        was_redacted=was_redacted,
        duration_ms=duration_ms,
        status=status,
        error_message=error_message
    )

    log.info("tool_invocation_complete",
             tool_name=invocation.tool_name,
             status=status,
             duration_ms=duration_ms,
             was_redacted=was_redacted)
    
    # Return response
    if status == "failed":
        raise HTTPException(
            status_code=502,
            detail=error_message or "Tool execution failed"
        )
    
    return {
        "success": True,
        "output": output,
        "metadata": {
            "tool_name": invocation.tool_name,
            "tool_id": tool_id,
            "duration_ms": duration_ms,
            "was_redacted": was_redacted,
            "threats_detected": output_threats if output_threats else None
        }
    }


# ============================================================================
# TOOL PERMISSIONS (RBAC)
# ============================================================================

@router.post("/tools/{tool_id}/permissions")
async def set_tool_permissions(
    tool_id: str,
    permissions: ToolPermission,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """
    Set permissions for a tool.

    Only org owners/admins can modify permissions.
    """
    organization_id = auth["organization_id"]
    await require_org_admin(auth)

    # Verify tool belongs to org
    tool_result = await resources.supabase.table("tools").select("id, requires_approval").eq(
        "id", tool_id
    ).eq("organization_id", organization_id).single().execute()

    if not tool_result.data:
        raise HTTPException(status_code=404, detail="Tool not found")
    required = bool(tool_result.data.get("requires_approval"))

    # Update tool permissions
    result = await resources.supabase.table("tools").update({
        "allowed_roles": permissions.allowed_roles,
        "allowed_agents": permissions.allowed_agents,
        "requires_approval": permissions.requires_approval,
        "max_calls_per_minute": permissions.max_calls_per_minute
    }).eq("id", tool_id).execute()

    if permissions.requires_approval != required:
        await _record_requirement_change(auth, "tools", tool_id, permissions.requires_approval)

    return {"success": True, "tool_id": tool_id}


@router.get("/tools/{tool_id}/permissions")
async def get_tool_permissions(
    tool_id: str,
    auth: Dict = Depends(get_user_and_org_from_jwt)
):
    """Get current permissions for a tool."""
    organization_id = auth["organization_id"]
    
    result = await resources.supabase.table("tools").select(
        "id, name, allowed_roles, allowed_agents, requires_approval, max_calls_per_minute"
    ).eq("id", tool_id).or_(
        _visible_to(organization_id)
    ).single().execute()
    
    if not result.data:
        raise HTTPException(status_code=404, detail="Tool not found")
    
    return {"permissions": result.data}


# ============================================================================
# TOOL APPROVAL WORKFLOW ENDPOINTS
# ============================================================================

class ApprovalAction(BaseModel):
    """Action on a pending approval."""
    action: str = Field(..., pattern="^(approve|reject)$")
    reason: Optional[str] = Field(None, max_length=500)


_APPROVAL_COLUMNS = (
    "id, organization_id, tool_id, tool_name, agent_session_id, requested_by, risk_level, status, "
    "created_at, expires_at, approved_by, approved_at, rejection_reason, used_at, outcome, "
    "request_hash, request_canonical"
)
_APPROVAL_STATUSES = ("pending", "approved", "rejected", "expired", "used")


@router.get("/approvals")
async def list_pending_approvals(
    status: str = "pending",
    user_id: str = Depends(get_person_from_jwt),
):
    """
    The requests of every organization the person is an owner or admin of, newest first,
    at most 100. `request` is the exact call, with hidden characters written as \\uXXXX.
    """
    if status not in _APPROVAL_STATUSES:
        raise HTTPException(status_code=400, detail=f"status is one of {', '.join(_APPROVAL_STATUSES)}")
    organizations = [org for org, role in (await _org_roles(user_id)).items() if role in ("owner", "admin")]
    if not organizations:
        raise HTTPException(status_code=403, detail="Only an owner or admin reads an organization's approvals")

    # A request past its time may still be stored as pending or approved.
    stored = ["pending", "approved", "expired"] if status == "expired" else [status]
    result = await resources.supabase.table("tool_approvals").select(_APPROVAL_COLUMNS).in_(
        "organization_id", organizations
    ).in_("status", stored).order("created_at", desc=True).limit(100).execute()
    approvals = [view for view in map(approval_view, result.data or []) if view["status"] == status]
    return {"approvals": approvals, "count": len(approvals)}


@router.get("/approvals/{approval_id}")
async def get_approval_status(
    approval_id: str,
    user_id: str = Depends(get_person_from_jwt),
):
    """
    One request, for an owner or admin of its organization, or for the person whose call it
    is: an agent polls this.
    """
    row = None
    if canonical_uuid(approval_id):
        result = await resources.supabase.table("tool_approvals").select(_APPROVAL_COLUMNS).eq(
            "id", canonical_uuid(approval_id)
        ).limit(1).execute()
        row = result.data[0] if result.data else None
    role = (await _org_roles(user_id)).get(str(row["organization_id"])) if row else None
    if not role or (role not in ("owner", "admin") and str(row["requested_by"]) != str(user_id)):
        raise HTTPException(status_code=404, detail="Approval request not found")
    return {"approval": approval_view(row)}


@router.post("/approvals/{approval_id}")
async def process_approval(
    approval_id: str,
    action: ApprovalAction,
    user_id: str = Depends(get_person_from_jwt),
):
    """
    Approve or reject one request. An owner or admin of the request's organization decides,
    never the person who made the call, and the first decision wins. The database checks all
    of it in one transaction (fn_decide_tool_approval). Approving runs nothing: the same
    request has to be sent again within 10 minutes, and it runs once.
    """
    if not canonical_uuid(approval_id):
        raise HTTPException(status_code=404, detail="Approval request not found")
    approve = action.action == "approve"
    try:
        result = (await resources.supabase.rpc("fn_decide_tool_approval", {
            "p_approval_id": canonical_uuid(approval_id),
            "p_user_id": user_id,
            "p_approve": approve,
            "p_reason": action.reason,
        })).data or {}
    except Exception as e:
        log_error_safe(log, "tool_approval_decision_failed", e)
        raise HTTPException(status_code=503, detail="The decision could not be recorded")

    refusals = {
        "not_found": (404, "Approval request not found"),
        "forbidden": (403, "Only an owner or admin of the request's organization decides it"),
        "own_request": (403, "The person who made the call cannot decide it"),
        "closed": (409, f"The request is already {result.get('status')}"),
    }
    outcome = result.get("outcome")
    if outcome in refusals:
        status_code, message = refusals[outcome]
        raise HTTPException(status_code=status_code, detail=message)
    if outcome != "decided":
        raise HTTPException(status_code=503, detail="The decision could not be recorded")

    # The rejection's reason stays in the request's row: it is the person's text, not the log's.
    log.info("tool_approval_decided", approval_id=approval_id, status=result["status"], decided_by=user_id)
    return {
        "success": True,
        "approval_id": approval_id,
        "status": result["status"],
        "tool_name": shown(result.get("tool_name")),
        "expires_at": result.get("expires_at"),
        "message": (
            "Approved. The call has not run: the same request runs once when it is sent again within 10 minutes."
            if approve else "Rejected. The same request is refused for the next hour."
        ),
    }


# ============================================================================
# HEALTH CHECK
# ============================================================================

@router.get("/health")
async def mcp_health():
    """MCP subsystem health check."""
    return {
        "status": "healthy",
        "subsystem": "mcp",
        "version": "1.0.0"
    }

