"""Generate tool-specific copies of the shared agents and skills.

Source of truth (edit these):
  .agents/skills/<name>/...        skills (read directly by Codex and Antigravity)
  .agents/agents/<name>.md         subagents (Claude-style frontmatter + markdown body)

Generated (never edit by hand; re-run this script):
  .claude/skills/<name>/...        Claude Code skills
  .claude/agents/<name>.md         Claude Code subagents
  .codex/agents/<name>.toml        Codex custom agents

Usage: python tools/sync_agents.py
"""

import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_SKILLS = ROOT / ".agents" / "skills"
SRC_AGENTS = ROOT / ".agents" / "agents"
CLAUDE_SKILLS = ROOT / ".claude" / "skills"
CLAUDE_AGENTS = ROOT / ".claude" / "agents"
CODEX_AGENTS = ROOT / ".codex" / "agents"
BANNER = "<!-- GENERATED from .agents/ by tools/sync_agents.py. Edit the source there, not this copy. -->\n"
TOML_BANNER = "# GENERATED from .agents/agents/ by tools/sync_agents.py. Edit the source there.\n"
FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.DOTALL)


def write_lf(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def split_frontmatter(md: str) -> tuple[dict[str, str], str, str]:
    """Return (metadata, frontmatter block including the closing ---, body)."""
    match = FRONTMATTER.match(md)
    if not match:
        raise ValueError("missing frontmatter")
    raw, body = match.group(1), match.group(2)
    meta = {}
    for line in raw.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip()
    return meta, f"---\n{raw}\n---\n", body.lstrip()


def toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sync_skill(skill: Path) -> None:
    dest = CLAUDE_SKILLS / skill.name
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(skill, dest)
    skill_md = dest / "SKILL.md"
    _, head, body = split_frontmatter(skill_md.read_text(encoding="utf-8"))
    write_lf(skill_md, head + BANNER + "\n" + body)


def sync_agent(src: Path) -> None:
    meta, head, body = split_frontmatter(src.read_text(encoding="utf-8"))
    write_lf(CLAUDE_AGENTS / src.name, head + BANNER + "\n" + body)
    # A literal ''' in the body would close the TOML multi-line string early.
    safe_body = body.replace("'''", '"""')
    toml = (
        TOML_BANNER
        + f"name = {toml_string(meta['name'])}\n"
        + f"description = {toml_string(meta['description'])}\n"
        + f"developer_instructions = '''\n{safe_body}'''\n"
    )
    write_lf(CODEX_AGENTS / f"{src.stem}.toml", toml)


def main() -> None:
    for folder in (CLAUDE_SKILLS, CLAUDE_AGENTS, CODEX_AGENTS):
        folder.mkdir(parents=True, exist_ok=True)
    for skill in sorted(p for p in SRC_SKILLS.iterdir() if p.is_dir()):
        sync_skill(skill)
        print(f"skill  {skill.name} -> .claude/skills/{skill.name}")
    for agent in sorted(SRC_AGENTS.glob("*.md")):
        sync_agent(agent)
        print(f"agent  {agent.stem} -> .claude/agents, .codex/agents")


if __name__ == "__main__":
    main()
