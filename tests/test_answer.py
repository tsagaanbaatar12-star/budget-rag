from budget_rag.answer import STATUS_CODES

# These are the budget_status codes that really occur in corpus.jsonl (checked 2026-12-08).
CORPUS_STATUSES = {
    "initially_enacted",
    "amended_enacted",
    "budget_ceiling_not_appropriation",
    "budget_ceiling_rounding_difference",
}


def test_every_status_filter_matches_at_least_one_corpus_status():
    # Regression: filters used Mongolian words, the corpus uses English codes,
    # so "Төсвийн хязгаар гэж юу вэ?" filtered out every document.
    for code in STATUS_CODES.values():
        assert any(code in status for status in CORPUS_STATUSES), code
