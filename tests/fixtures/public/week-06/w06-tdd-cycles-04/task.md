# Normalize labels with TDD

Extend `normalize_label` in `src/labels.py` using two test-first cycles: first strip leading and trailing Unicode whitespace, then casefold Unicode text (for example `Straße` becomes `strasse`). Internal spaces must be preserved and empty input must remain empty; treat these as boundary cases to cover in your tests, not as separate cycles. Review the final implementation and refactor only if useful, verifying any refactor with the same command. Explain coverage and the refactor decision.
