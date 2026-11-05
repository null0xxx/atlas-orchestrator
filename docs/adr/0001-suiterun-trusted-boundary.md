# 0001: Suiterun Trusted Operator Boundary

`scripts/suiterun.py:88` invokes `subprocess.run(..., shell=True)` to execute operator-supplied verification commands (`verify_cmd`). We accept and formalize this as a named trusted boundary because the command is supplied exclusively by the authenticated operator or internal runner harness, any execution failure safely degrades to `{}` without escalating privileges, and static analysis alarms at this line are expected rather than indicative of an unauthenticated injection vulnerability.
