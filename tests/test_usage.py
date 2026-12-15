"""Question counts (usage.py): counts only, never the question's text; counting never breaks an answer."""
import json
import re

from budget_rag import usage
from budget_rag.config import PROJECT_ROOT


def test_questions_are_counted_per_day_and_kind(tmp_path):
    path = tmp_path / "counts.sqlite3"
    for route, outcome in (("sql", usage.ANSWERED), ("sql", usage.ANSWERED), ("rag", usage.NO_INFO)):
        assert usage.record(route, outcome, path=path, day="2026-12-10")
    usage.record("glossary", usage.ANSWERED, latin=True, llm=True, path=path, day="2026-12-11")
    usage.record("none", usage.ERROR, path=path, day="2026-12-11")
    newest, oldest = usage.daily(path)
    assert oldest == {"Өдөр": "2026-12-10", "Асуулт": 3, "Хүснэгтээс": 2, "Баримтаас": 1, "Холимог": 0,
                      "Нэр томьёо": 0, "«Санд алга»": 1, "Алдаа": 0, "Латин үсгээр": 0, "Gemini бичсэн": 0,
                      "Gemini дахин уншсан": 0}
    assert (newest["Асуулт"], newest["Нэр томьёо"], newest["Алдаа"], newest["Латин үсгээр"]) == (2, 1, 1, 1)


def test_counting_can_be_turned_off(monkeypatch, tmp_path):
    monkeypatch.setenv("BUDGET_RAG_USAGE", "off")
    assert usage.usage_path() is None
    assert not usage.record("sql", usage.ANSWERED)
    assert usage.daily() == []


def test_a_failure_never_reaches_the_answer(tmp_path):
    folder = tmp_path / "a_folder"
    folder.mkdir()
    assert not usage.record("sql", usage.ANSWERED, path=folder)  # cannot open a folder as a database
    assert usage.daily(tmp_path / "missing.sqlite3") == []


def test_only_the_last_days_are_listed(tmp_path, monkeypatch):
    path = tmp_path / "counts.sqlite3"
    monkeypatch.setattr(usage, "today", lambda: "2026-12-10")
    for day in ("2026-11-01", "2026-12-09", "2026-12-10"):
        usage.record("sql", usage.ANSWERED, path=path, day=day)
    assert [row["Өдөр"] for row in usage.daily(path, days=7)] == ["2026-12-10", "2026-12-09"]


def test_the_kind_of_each_question_is_counted(tmp_path):
    path = tmp_path / "counts.sqlite3"
    usage.record("sql", usage.ANSWERED, topic="ministry_budget", year=2025, path=path)
    usage.record("sql", usage.NO_INFO, topic="ministry_budget", need="other_years", year=2019, path=path)
    usage.record("sql", usage.ANSWERED, topic="payments_total", need="average", path=path)
    usage.record("rag", usage.ANSWERED, topic="DROP TABLE", need="a name", year=99999, path=path)  # not stored
    found = usage.kinds(path)
    assert found["topics"] == [{"Төрөл": "Яамны төсөв", "Асуулт": 2, "«Санд алга»": 1},
                               {"Төрөл": "Шилэн дансны нийт төлбөр", "Асуулт": 1, "«Санд алга»": 0}]
    assert found["needs"] == [{"Хүссэн тооцоо": "Дундаж", "Асуулт": 1},
                              {"Хүссэн тооцоо": "Санд байхгүй он", "Асуулт": 1}]
    assert found["years"] == [{"Он": 2025, "Асуулт": 1, "«Санд алга»": 0}, {"Он": 2019, "Асуулт": 1, "«Санд алга»": 1}]
    assert b"DROP" not in path.read_bytes() and b"a name" not in path.read_bytes()


def test_counts_of_the_first_version_are_kept(tmp_path):
    import sqlite3

    path = tmp_path / "counts.sqlite3"
    with sqlite3.connect(path) as connection:  # the table as it was before topic / need / year
        connection.execute("CREATE TABLE question_counts (day TEXT, route TEXT, outcome TEXT, latin INTEGER, "
                           "llm INTEGER, count INTEGER)")
        connection.execute("INSERT INTO question_counts VALUES ('2026-12-10', 'sql', 'answered', 0, 0, 4)")
    usage.record("sql", usage.ANSWERED, path=path, day="2026-12-10")
    assert usage.daily(path)[0]["Асуулт"] == 5


class FakeResponse:
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_supabase_gets_one_call_with_categories_only(monkeypatch):
    sent = []
    monkeypatch.setattr(usage.urllib.request, "urlopen", lambda request, timeout: sent.append(request) or FakeResponse())
    count = usage.Count("2026-12-10", "sql", "ministry_budget", usage.NO_INFO, "other_years", 2019, True, False, True)
    assert usage.send_to_supabase(count, "https://abc.supabase.co", "sb_publishable_test")
    [request] = sent
    assert request.full_url == "https://abc.supabase.co/rest/v1/rpc/record_question"
    assert request.get_header("Apikey") == "sb_publishable_test" and not request.get_header("Authorization")
    assert json.loads(request.data) == {"p_day": "2026-12-10", "p_route": "sql", "p_topic": "ministry_budget",
                                        "p_outcome": "no_info", "p_need": "other_years", "p_year": 2019,
                                        "p_latin": True, "p_llm": False, "p_reread": True}


def test_a_supabase_failure_is_logged_without_the_key(monkeypatch, caplog):
    def refuse(request, timeout):
        raise usage.urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(usage.urllib.request, "urlopen", refuse)
    assert not usage.send_to_supabase(usage.Count("2026-12-10", "sql"), "https://abc.supabase.co", "sb_secret_x")
    assert "HTTP 401" in caplog.text and "sb_secret_x" not in caplog.text


def test_record_sends_in_the_background_only_when_supabase_is_set(monkeypatch, tmp_path):
    import threading

    sent, done = [], threading.Event()
    monkeypatch.setattr(usage, "send_to_supabase", lambda count, url, key: sent.append((count, url)) or done.set())
    usage.record("sql", usage.ANSWERED, path=tmp_path / "a.sqlite3")
    assert not sent  # tests never have a Supabase target (conftest.no_supabase)
    monkeypatch.setattr(usage, "supabase_target", lambda: ("https://abc.supabase.co", "sb_publishable_test"))
    usage.record("sql", usage.ANSWERED, topic="coverage", path=tmp_path / "a.sqlite3")
    assert done.wait(5) and sent[0][0].topic == "coverage"
    monkeypatch.setenv("BUDGET_RAG_USAGE", "off")  # off turns Supabase off too
    sent.clear()
    assert not usage.record("sql", usage.ANSWERED) and not sent


def test_supabase_needs_an_https_url_and_a_key(monkeypatch):
    monkeypatch.undo()  # the real supabase_target, not the conftest stub
    monkeypatch.setenv("SUPABASE_URL", "https://abc.supabase.co/")
    monkeypatch.setenv("SUPABASE_KEY", "sb_publishable_test")
    assert usage.supabase_target() == ("https://abc.supabase.co", "sb_publishable_test")
    monkeypatch.setenv("SUPABASE_URL", "http://abc.supabase.co")
    assert usage.supabase_target() is None
    monkeypatch.delenv("SUPABASE_KEY")
    monkeypatch.setenv("SUPABASE_URL", "https://abc.supabase.co")
    assert usage.supabase_target() is None


def test_the_supabase_setup_allows_exactly_the_kinds_the_app_sends():
    from budget_rag.question_types import NEEDS, TOPICS

    sql = (PROJECT_ROOT / "deploy" / "supabase_question_counts.sql").read_text(encoding="utf-8")
    checks = {name: set(re.findall(r"'(\w*)'", re.search(rf"{name} text not null check \(([^)]*)\)", sql).group(1)))
              for name in ("route", "topic", "outcome", "need")}
    assert checks == {"route": set(usage.ROUTES), "topic": {"", *TOPICS}, "outcome": set(usage.OUTCOMES),
                      "need": {"", *NEEDS}}
    parameters = re.search(r"function public\.record_question\(([^)]*)\)", sql).group(1)
    assert re.findall(r"p_(\w+)", parameters) == list(usage.DIMENSIONS)
    assert "grant execute on function public.record_question" in sql and "to anon;" in sql
    assert "enable row level security" in sql and "create policy" not in sql


def test_likes_are_anonymous_and_separate_from_question_counts(tmp_path, monkeypatch):
    path = tmp_path / "counts.sqlite3"
    monkeypatch.setattr(usage, "today", lambda: "2026-11-01")
    assert usage.record_like("rag", "documents", path=path)
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    assert usage.record("sql", usage.ANSWERED, path=path)
    assert usage.record_like("sql", "ministry_budget", path=path)
    assert usage.record_like("sql", "ministry_budget", path=path)
    assert usage.record_like("private route", "private name", path=path)
    assert usage.like_statistics(path, days=30) == {
        "days": [{"Өдөр": "2026-12-15", "Таалагдсан": 3}],
        "topics": [{"Төрөл": "Яамны төсөв", "Таалагдсан": 2}, {"Төрөл": "Ангилаагүй", "Таалагдсан": 1}],
    }
    assert sum(row["Асуулт"] for row in usage.daily(path)) == 1
    assert b"private" not in path.read_bytes()
    assert not usage.record_like("sql", "ministry_budget", path=tmp_path)
    monkeypatch.setenv("BUDGET_RAG_USAGE", "off")
    assert not usage.record_like("sql", "ministry_budget")
    assert usage.like_statistics() == {"days": [], "topics": []}


def test_only_enabled_supabase_receives_like_aggregates(monkeypatch, tmp_path):
    import threading

    done = threading.Event()
    sent = []
    monkeypatch.setattr(usage, "today", lambda: "2026-12-15")
    monkeypatch.setattr(usage, "supabase_target", lambda: ("https://abc.supabase.co", "sb_publishable_test"))
    monkeypatch.setattr(usage.urllib.request, "urlopen",
                        lambda request, timeout: sent.append(request) or done.set() or FakeResponse())
    monkeypatch.delenv("SUPABASE_ANSWER_LIKES", raising=False)
    path = tmp_path / "counts.sqlite3"
    assert usage.record_like("sql", "ministry_budget", path=path)
    assert not sent
    monkeypatch.setenv("SUPABASE_ANSWER_LIKES", "1")
    assert usage.record_like("sql", "ministry_budget", path=path)
    assert done.wait(5)
    [request] = sent
    assert request.full_url == "https://abc.supabase.co/rest/v1/rpc/record_answer_like"
    assert json.loads(request.data) == {"p_day": "2026-12-15", "p_route": "sql", "p_topic": "ministry_budget"}


def test_supabase_like_rpc_uses_the_same_allowed_route_and_topics():
    from budget_rag.question_types import TOPICS

    sql = (PROJECT_ROOT / "deploy" / "supabase_answer_likes.sql").read_text(encoding="utf-8")
    for name, values in [("route", set(usage.ROUTES)), ("topic", {"", *TOPICS})]:
        check = re.search(rf"{name} text not null check \(([^)]*)\)", sql)
        assert set(re.findall(r"'(\w*)'", check.group(1))) == values
    assert "enable row level security" in sql and "create policy" not in sql
    assert "grant execute on function public.record_answer_like(date, text, text) to anon" in sql
