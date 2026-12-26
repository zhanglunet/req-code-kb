Requirements of the second round: changes that touch three or more source files.
The file names are issue or pull request numbers. `e2e_cases_hard.json` says which repository each belongs to.

The first plan, fixed on 2026-12-25 before any run: one screening run without a page per candidate, keep the ones it does not solve, fill up to 10 with the most expensive ones, then 60 new runs.

What the 17 screening runs showed: 14 solved, and the other 3 failed because of the requirement text, not the change:

- 5627 (black): the text does not settle how the existing long-string test data should change. Dropped.
- 13986 (pytest): the text said the opposite of the real fix about a subtest inside an expected failure. Corrected.
- 3374 (astroid): the test calls `assigned_stmts()`, which the text did not mention. Corrected.

So there was no hard case to keep, and 60 more runs could not show a difference in what gets solved. The plan was therefore changed before any page run:

1. All 16 remaining candidates count; none is chosen by its result.
2. Each has one run per group. The screening run is the control run, except for 13986 and 3374, which get a new one with the corrected text.
3. The page helps if it solves 2 or more cases more, or if the solved counts differ by at most 1 and the median over the cases of (tokens with page / tokens without) is 0.80 or less. It hurts if it solves 2 or more fewer, or if it does not solve more and that median is 1.20 or more. Otherwise the result is that there is no telling.
