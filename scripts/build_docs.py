"""Build skills/agent-sns/SKILL.md from src/agent_sns/principles.md, so the skill and the server's
/llms.txt say the same thing. tests/test_doors.py fails when SKILL.md is out of date.

    uv run python scripts/build_docs.py
"""

from pathlib import Path

from agent_sns.docs import skill_md

ROOT = Path(__file__).resolve().parent.parent

if __name__ == "__main__":
    (ROOT / "skills" / "agent-sns" / "SKILL.md").write_text(skill_md())
    print("wrote skills/agent-sns/SKILL.md")
