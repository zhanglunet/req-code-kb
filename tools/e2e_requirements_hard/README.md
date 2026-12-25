Requirements of the second round: changes that touch three or more source files.
The file names are issue or pull request numbers. `e2e_cases_hard.json` says which repository each belongs to.

How the counting cases are chosen, fixed on 2026-12-25 before any screening run:

1. Every candidate gets one screening run without a knowledge page. It does not count towards the result.
2. A candidate that this run does not solve is kept, unless the failing tests ask for something that the requirement does not say.
3. If that leaves fewer than 10 cases, the solved candidates that used the most tokens fill the rest. If it leaves more, the ones that used the most tokens are kept.
4. Page runs start only after the choice is made. The counting runs are new ones in both groups.
