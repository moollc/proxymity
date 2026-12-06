# Proxymity Agent Skills

This directory contains portable, tool-neutral skills for working with Proxymity, a native proxy and dailies utility for DaVinci Resolve Studio 21+.

## Available Skills

| Skill | Purpose | Entry Point |
|---|---|---|
| `proxymity` | Install, operate, automate, and troubleshoot Proxymity (GUI, burn-in presets, audio routing, CLI, Resolve linking, and architecture). | [proxymity/SKILL.md](proxymity/SKILL.md) |

## Installing a Skill Folder

Each skill is a self-contained folder (`SKILL.md` plus `references/`) with plain markdown and no runtime-specific syntax. To make a skill available to an AI coding assistant, copy or symlink the `proxymity/` folder into your tool's skills directory:

- **Shared user skills directory**: `~/.agents/skills/proxymity`
- **Project-local skills directory**: `<project-root>/.skills/proxymity` or `<project-root>/skills/proxymity`
- **Tool-specific user directories**: place or symlink `proxymity/` inside the `skills/` folder under your agent's home configuration directory (for example, `~/.codex/skills/proxymity` or `~/.claude/skills/proxymity`).

When using a skill manually, read `proxymity/SKILL.md` first, then open only the files in `proxymity/references/` needed for the task.
