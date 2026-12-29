/**
 * Every request that changes something goes through authenticatedFetch in lib/api.ts: the engine
 * refuses one that lacks the header it adds, and the button behind it does nothing. This reads the
 * sources and reports each request made past the helper that does not show it only reads.
 */

import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'

const SRC = join(__dirname, '..')
const HELPER = 'lib/api.ts'
const READS = ['GET', 'HEAD', 'OPTIONS']

// The options have to say, where they are written, that the request only reads.
function readsOnly(options?: ts.Expression): boolean {
  if (!options) return true
  if (!ts.isObjectLiteralExpression(options)) return false
  return options.properties.every((property) => {
    if (ts.isSpreadAssignment(property)) return false
    if (property.name.getText() !== 'method') return true
    return (
      ts.isPropertyAssignment(property) &&
      ts.isStringLiteralLike(property.initializer) &&
      READS.includes(property.initializer.text.toUpperCase())
    )
  })
}

function pastTheHelper(code: string): number[] {
  const source = ts.createSourceFile('source.tsx', code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const lines: number[] = []
  const report = (node: ts.Node) =>
    lines.push(source.getLineAndCharacterOfPosition(node.getStart()).line + 1)

  const visit = (node: ts.Node) => {
    if (ts.isCallExpression(node) && /^(window\.|globalThis\.)?fetch$/.test(node.expression.getText())) {
      const [target, options] = node.arguments
      if (!readsOnly(options) || (target && ts.isNewExpression(target) && target.expression.getText() === 'Request')) {
        report(node)
      }
    }
    if (ts.isNewExpression(node) && node.expression.getText() === 'XMLHttpRequest') report(node)
    if (ts.isPropertyAccessExpression(node) && node.name.text === 'sendBeacon') report(node)
    ts.forEachChild(node, visit)
  }
  visit(source)
  return lines
}

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sources(path)
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name) ? [path] : []
  })
}

describe('requests that change something', () => {
  it('are caught when planted', () => {
    const planted = [
      `await fetch(url, { method: 'DELETE', headers: { Authorization: token } })`,
      `await window.fetch(url, { method: 'post', body })`,
      `return fetch(url, { ...options, headers })`,
      `fetch(url, init)`,
      `fetch(url, { method })`,
      `fetch(url, { method: editing ? 'PUT' : 'GET' })`,
      `fetch(new Request(url, { method: 'PATCH' }))`,
      `navigator.sendBeacon(url, body)`,
      `const request = new XMLHttpRequest()`,
    ]
    for (const code of planted) expect(pastTheHelper(code), code).toEqual([1])
  })

  it('are not seen in a read, or in a call to the helper', () => {
    const allowed = [
      `fetch('/path')`,
      `fetch(url, { headers: { Authorization: token } })`,
      `fetch(url, { method: 'get', signal })`,
      `authenticatedFetch(url, { method: 'POST', body }, token)`,
      `const sample = "fetch(url, { method: 'POST' })"`,
    ]
    for (const code of allowed) expect(pastTheHelper(code), code).toEqual([])
  })

  it('all go through the helper', () => {
    const files = sources(SRC)
    expect(files.length).toBeGreaterThan(50)
    const found = files
      .map((path) => [relative(SRC, path), path])
      .filter(([name]) => name !== HELPER)
      .flatMap(([name, path]) => pastTheHelper(readFileSync(path, 'utf8')).map((line) => `${name}:${line}`))
    expect(found).toEqual([])
  })
})
