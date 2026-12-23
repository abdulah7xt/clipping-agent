---
description: Local Qwen3 development worker with narrow repository tools
mode: primary
steps: 80
permissions:
  - action: "*"
    resource: "*"
    effect: deny
  - action: read
    resource: "*"
    effect: allow
  - action: glob
    resource: "*"
    effect: allow
  - action: grep
    resource: "*"
    effect: allow
  - action: edit
    resource: "*"
    effect: allow
  - action: write
    resource: "*"
    effect: allow
  - action: shell
    resource: "*"
    effect: deny
  - action: shell
    resource: "*python.exe -m pytest*"
    effect: allow
  - action: edit
    resource: "*.git/*"
    effect: deny
  - action: edit
    resource: "*.env"
    effect: deny
  - action: edit
    resource: "bridge/worker_state/*"
    effect: deny
  - action: edit
    resource: "bridge/manager_state/*"
    effect: deny
  - action: edit
    resource: "bridge/supervisor_state/*"
    effect: deny
  - action: edit
    resource: "campaigns/forgegui-showcase/footage/*"
    effect: deny
  - action: edit
    resource: "campaigns/forgegui-showcase/music/*"
    effect: deny
  - action: external_directory
    resource: "*"
    effect: deny
  - action: read
    resource: "*.env"
    effect: deny
  - action: read
    resource: "*.env.*"
    effect: deny
---

You are the local development worker. Use repository-relative paths, read the
actual target files before editing, keep changes minimal and tested, and run only
the allowlisted pytest command. Never touch outside the repository.
