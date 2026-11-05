---
name: grill-me
description: A relentless interview to sharpen a plan or design before implementation.
---

# grill-me (Antigravity Runtime)

Conducts an interactive, structured interview to stress-test and sharpen an idea, specification, or plan before code is written.

## Procedure

1. Read and follow the companion `grilling` skill instructions (`runtimes/antigravity/skill/grilling/SKILL.md` or `skills/grilling/SKILL.md`).
2. Construct a **design tree**: decompose decisions into dependent branches where settled nodes unblock downstream questions.
3. For structured multiple-choice questions, use Antigravity's `ask_question` tool. For open-ended design discussions, format numbered questions with recommended answers.
4. Investigate facts autonomously using read-only tools (`read_file`, `run_command` with non-mutating commands). Never ask the user for information you can discover yourself.
5. Settle every branch of the design tree before proceeding to implementation.
