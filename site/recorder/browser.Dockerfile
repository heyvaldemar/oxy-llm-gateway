# Chromium with the Playwright module that drives it: for the camera (dashboard
# pictures) and for tests/browser.py. The base image has the browsers only.
FROM mcr.microsoft.com/playwright/python:v1.55.0-noble@sha256:640d578aae63cfb632461d1b0aecb01414e4e020864ac3dd45a868dc0eff3078
RUN pip install --no-cache-dir --break-system-packages playwright==1.55.0
