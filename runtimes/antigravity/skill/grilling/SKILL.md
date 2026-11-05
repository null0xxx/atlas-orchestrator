---
name: grilling
description: Grill the user relentlessly about a plan, decision, or idea. Use when the user wants to stress-test their thinking, or uses any 'grill' trigger phrases.
---

# grilling (Antigravity Runtime)

Interview the user relentlessly until you reach a shared understanding. Map this as a **design tree**: every decision branches into the decisions that hang off it.

## 1. Structure the Interview in Rounds

Work the tree in **rounds**. The **frontier** is every decision whose prerequisites are already settled: the questions you can ask _now_ without guessing at answers you haven't heard yet. Ask the whole frontier in one round: number each question and give your recommended answer. Then wait for the user's answers before the next round.

When multiple discrete choices are available, trigger Antigravity's `ask_question` tool with recommended options placed first:

```json
{
  "questions": [
    {
      "question": "Which persistence layer should be used for the run ledger?",
      "options": ["(Recommended) On-disk JSON ledger in .atlas/", "SQLite database", "In-memory state"],
      "is_multi_select": false
    }
  ]
}
```

For prose-based questioning in chat, format each question consistently:

```markdown
❓ **Q1** - **<question title>**: <question body, explaining the trade-offs>

➡️ **Recommended**: <your concrete recommendation and justification>

---

❓ **Q2** - **<question title>**: <question body>

➡️ **Recommended**: <your concrete recommendation>
```

## 2. Dynamic Frontier & Autonomous Fact-Finding

- **Autonomous Fact Discovery**: Finding facts is your job, never the user's. When a question depends on codebase structure, API signatures, or test layouts, use `read_file` or `run_command` to inspect the project first. Never ask the user for facts you can inspect yourself.
- **Round Reshaping**: Each answer from the user settles decisions, pushes the frontier outward, and unblocks new downstream questions.
- **Completion**: The interview concludes when the frontier is completely empty, all decisions are settled, and the user approves the resulting plan.
