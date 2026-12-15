"""Streamlit web app: Chat (questions answered with sources), Overview (fixed figures) and Review (what a
person should check: reporting gaps, doubtful amounts, unusual payments; names of individuals hidden).

Run from the repository root:  streamlit run streamlit_app.py
The app only reads the index (data/index/budget_rag.sqlite3, or BUDGET_RAG_INDEX); build it with
`python -m budget_rag ingest`. Numbers come from answer.py / overview.py, never from the LLM.
"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from . import overview, review, usage
from .conversation import ConversationContext, answer_turn
from .config import INDEX_PATH, PUBLIC_INDEX_PATH, Settings
from .completeness import DISCLAIMER
from .db import connect_readonly
from .transliteration import is_latin

TITLE = "Соёл, спорт, аялал жуулчлал, залуучуудын яамны төсвийн туслах"
MAX_QUESTION = 500  # characters; keeps one question from using up the free LLM quota
BAR_COLOR = "#2370cd"
EXAMPLES = (
    "Яамны 2026 оны төсөв хэд вэ?",
    "2025 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?",
    "Төсвийн хязгаар гэж юу вэ?",
    "Улсын төсвийн гол бүрдүүлэгчид хэн бэ?",
    "Yamnii 2026 onii tusuv hed ve?",
)
# Shown under an answer. Answers computed from the tables get no line: "SQL" means nothing to a citizen
# (owner, 2026-12-10), and their sources are listed in the answer itself.
ROUTE_LABELS = {
    "rag": "Баримт бичгээс хайв",
    "glossary": "Нэр томьёоны толиос",
}


def index_path() -> Path:
    """BUDGET_RAG_INDEX, else the full local index, else the public copy in git (on the server)."""
    if os.environ.get("BUDGET_RAG_INDEX"):
        return Path(os.environ["BUDGET_RAG_INDEX"])
    return INDEX_PATH if INDEX_PATH.is_file() else PUBLIC_INDEX_PATH


SECRET_SETTINGS = ("LLM_PROVIDER", "LLM_MODEL", "GEMINI_API_KEY", "TOP_K", "LLM_REREAD", "SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_ANSWER_LIKES",
                   "EMBEDDING_PROVIDER", "EMBEDDING_MODEL")


def load_secrets() -> None:
    """On Streamlit hosting the settings come from the app's Secrets instead of .env."""
    try:
        secrets = {key: str(st.secrets[key]) for key in SECRET_SETTINGS if key in st.secrets}
    except Exception:  # no secrets file: running locally with .env
        return
    for key, value in secrets.items():
        os.environ.setdefault(key, value)


def follow_index_embedding(path: Path) -> None:
    """The index decides which embedding model reads the questions (2026-12-11: gemini-embedding-001), so
    publishing a new index needs no change in the Secrets. A model named in the Secrets still wins; a wrong
    one is reported by `retrieval.rank` instead of answering every document question "санд алга"."""
    try:
        with closing(connect_readonly(path)) as connection:
            models = [row[0] for row in connection.execute("SELECT DISTINCT embedding_model FROM evidence_chunks")]
    except (RuntimeError, sqlite3.Error):  # no index or an old one: main() and the answers say so
        return
    if len(models) == 1:
        os.environ.setdefault("EMBEDDING_PROVIDER", "gemini" if models[0].startswith("gemini-") else "local")
        os.environ.setdefault("EMBEDDING_MODEL", models[0])


def to_markdown(text: str) -> str:
    """Answers break lines with a single newline, which Markdown would join into one paragraph;
    '$' and '~' would start a formula or strike-through."""
    text = text.replace("$", r"\$").replace("~", r"\~")
    return re.sub(r"(?<!\n)\n(?!\n)", "  \n", text)


def ask(settings: Settings, question: str, *, context: ConversationContext | None = None) -> dict[str, object]:
    """The assistant's message: the answer in layers and how it was answered. A fresh read-only
    connection per question."""
    with closing(connect_readonly(index_path())) as connection:
        answer, route, next_context = answer_turn(connection, settings, question, context)
    # Counts and kinds only, never the question's text (owner, 2026-12-10; usage.py)
    missing = "одоогийн санд алга" in answer.short and not answer.partially_answered
    usage.record(route.kind, usage.NO_INFO if missing else usage.ANSWERED,
                 topic=answer.topic, need=answer.need, year=answer.year, latin=is_latin(question),
                 llm=bool(answer.written_by), reread=bool(answer.reread_by))
    return {"role": "assistant", "text": answer.short, "note": answer.note, "sources": answer.sources,
            "details": answer.details, "route": _how(route.kind, answer.written_by),
            "_like_kind": (route.kind, answer.topic), "_conversation": next_context}


def _how(kind: str, written_by: str) -> str:
    """The grey line under an answer: where it came from, and that AI wrote the text, without the model's name
    (owner, 2026-12-11: model names mean nothing to citizens)."""
    label = ROUTE_LABELS.get(kind, "")
    if written_by:
        label = (label + ", " if label else "") + "тайлбарыг хиймэл оюун бичив"
    return label


def _like_answer(index: int) -> None:
    message = st.session_state["messages"][index]
    if message.get("_liked"):
        return
    route, topic = message["_like_kind"]
    message["_liked"] = usage.record_like(route, topic)
    message["_like_failed"] = not message["_liked"]


def _show_message(message: dict[str, object], index: int | None = None) -> None:
    """The short answer, its sources, then the details folded ("Дэлгэрэнгүй")."""
    with st.chat_message(str(message["role"])):
        if message.get("note"):
            st.markdown(to_markdown(str(message["note"])))
        st.markdown(to_markdown(str(message["text"])))
        if message.get("sources"):
            st.markdown("**Эх сурвалж:**\n" + "\n".join(f"- {line}" for line in message["sources"]))
        if message.get("details"):
            with st.expander("Дэлгэрэнгүй"):
                st.markdown(to_markdown(str(message["details"])))
        if message.get("route"):
            st.caption(str(message["route"]))
        if index is not None and message.get("_like_kind") and usage.usage_path() is not None:
            liked = bool(message.get("_liked"))
            st.button("👍", key=f"answer-like-{index}", help="Үнэлгээ хадгалагдсан" if liked else "Хариулт тустай байсан",
                      disabled=liked, type="tertiary", on_click=_like_answer, args=(index,))
            if message.get("_like_failed"):
                st.caption("Үнэлгээг хадгалж чадсангүй. Дахин дарж болно.")


def chat_tab(settings: Settings) -> None:
    messages: list[dict[str, object]] = st.session_state.setdefault("messages", [])
    history = st.container()  # new messages go above the input box
    with history:
        if not messages:
            st.write("Яамны төсөв, зарцуулалт, нэр томьёоны талаар асуугаарай. Жишээ:")
            for example in EXAMPLES:
                if st.button(example, key=f"example:{example}"):
                    st.session_state["pending"] = example
        for index, message in enumerate(messages):
            _show_message(message, index)
    typed = st.chat_input("Асуултаа бичнэ үү (кирилл эсвэл латин үсгээр)", max_chars=MAX_QUESTION)
    question = typed or st.session_state.pop("pending", None)
    if not question:
        return
    with history:
        user = {"role": "user", "text": question}
        _show_message(user)
        with st.chat_message("assistant"), st.spinner("Хариу бэлдэж байна…"):
            try:
                reply = ask(settings, question, context=st.session_state.get("conversation"))
                st.session_state["conversation"] = reply.pop("_conversation")
            except RuntimeError as error:  # missing or outdated index
                usage.record("none", usage.ERROR)
                reply = {"role": "assistant", "text": f"Алдаа: {error}"}
        messages.extend([user, reply])
        st.rerun()


@st.cache_data(show_spinner=False)
def _table(name: str, year: int | None, path: str, stamp: int) -> overview.Table | list[overview.Figure]:
    """An overview table (or the headline figures), cached until the index file changes (`stamp`)."""
    with closing(connect_readonly(Path(path))) as connection:
        function = getattr(overview, name)
        return function(connection) if year is None else function(connection, year)


def _show_table(table: overview.Table, *, link_column: str | None = None) -> None:
    if not table.rows:
        st.info("Энэ талаарх мэдээлэл одоогийн санд алга.")
        return
    # Billions always with one decimal (457.5, 554.0); millions can be large, so with thousands separators.
    config = {column: st.column_config.NumberColumn(format="%.1f" if "тэрбум" in column else "localized")
              for column, value in table.rows[0].items() if isinstance(value, float)}
    if link_column:
        config[link_column] = st.column_config.LinkColumn(link_column, display_text="нээх")
    st.dataframe(pd.DataFrame(table.rows), hide_index=True, column_config=config, width="stretch")
    for note in table.notes:
        st.caption(note)
    if table.sources:
        st.caption("Эх сурвалж: " + ", ".join(table.sources))
    if table.details:  # never shown inside another expander (Streamlit does not nest them)
        with st.expander(table.details.title or "Дэлгэрэнгүй"):
            _show_table(table.details)


def _show_figures(figures: list[overview.Figure]) -> None:
    for column, figure in zip(st.columns(len(figures)), figures):
        with column:
            st.metric(figure.label, figure.value)
            st.caption(figure.note)


def _bar_chart(table: overview.Table, label: str, title: str, top: int = 15) -> None:
    """Horizontal bars of the published amount without the amounts that may be wrong (these can be
    thousands of times larger than everything else and would hide every other bar), in billions."""
    frame = pd.DataFrame(table.rows[:top])
    if frame.empty:
        return
    frame["Дүн (тэрбум ₮)"] = (frame[overview.PUBLISHED] - frame[overview.DOUBTFUL]) / 1000
    chart = alt.Chart(frame, title=title).mark_bar(color=BAR_COLOR, size=18, cornerRadiusEnd=4).encode(
        x=alt.X("Дүн (тэрбум ₮):Q", title="тэрбум төгрөг"),
        y=alt.Y(f"{label}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=1000)),  # never cut a name
        tooltip=[alt.Tooltip(f"{label}:N"), alt.Tooltip("Дүн (тэрбум ₮):Q", format=",.2f"),
                 alt.Tooltip(f"{overview.COUNT}:Q")],
    ).properties(height=26 * len(frame) + 40)
    st.altair_chart(chart, width="stretch")
    if (frame[overview.DOUBTFUL] > 0).any():
        st.caption("Графикт ⚠ бичилтийн алдаа бололтой дүнг хассан. Хүснэгтэд Шилэн дансанд бичигдсэнээр нь байна.")


def _budget_chart(table: overview.Table) -> None:
    """Stacked bars per year: current and capital spending in the law in force."""
    rows = [row for row in table.rows if overview.FINAL in row["Хууль"]]
    frame = pd.DataFrame([{"Он": row["Он"], "Зардал": kind, "Тэрбум ₮": row[f"{kind} (тэрбум ₮)"]}
                          for row in rows for kind in ("Урсгал", "Хөрөнгө оруулалт") if row[f"{kind} (тэрбум ₮)"] is not None])
    if frame.empty:
        return
    chart = alt.Chart(frame).mark_bar(size=48).encode(
        x=alt.X("Он:N", title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("Тэрбум ₮:Q", title="тэрбум төгрөг", stack="zero"),
        color=alt.Color("Зардал:N", scale=alt.Scale(range=[BAR_COLOR, "#9bb8d3"]), legend=alt.Legend(orient="bottom", title=None)),
        tooltip=["Он:N", "Зардал:N", alt.Tooltip("Тэрбум ₮:Q", format=",.1f")],
    ).properties(height=260)
    st.altair_chart(chart, width="stretch")


def overview_tab() -> None:
    path = str(index_path())
    stamp = index_path().stat().st_mtime_ns
    figures = _table("key_figures", None, path, stamp)
    if figures:
        _show_figures(figures)
    st.subheader("Яамны 2026 оны төсөв")
    _show_table(_table("ministry_budget", 2026, path, stamp))

    st.subheader("Яамны төсөв оноор (төсвийн тухай хуулиар)")
    by_law = _table("budget_by_year", None, path, stamp)
    _budget_chart(by_law)
    _show_table(by_law)

    st.subheader("Шилэн дансанд тайлагнасан төлбөр, оноор")
    _show_table(_table("payments_by_year", None, path, stamp))

    with closing(connect_readonly(index_path())) as connection:
        years = overview.years(connection)
    if not years:
        return
    year = st.selectbox("Он сонгох", years, index=min(1, len(years) - 1))  # the last full year by default
    by_payer = _table("payments_by_payer", year, path, stamp)
    # "зарцуулсан", not "төлсөн": the owner read "who paid" as paying the Ministry of Finance (2026-12-11)
    st.subheader(f"{year} онд аль байгууллага хэдийг зарцуулсан бэ")
    _bar_chart(by_payer, "Төлсөн байгууллага",
               f"{year}: хамгийн их зарцуулсан 15 байгууллага (Шилэн дансанд тайлагнасан 5 саяас дээш төлбөр)")
    with st.expander(f"Бүх {len(by_payer.rows)} байгууллагын хүснэгт"):
        _show_table(by_payer, link_column="Шилэн данс")

    by_category = _table("payments_by_category", year, path, stamp)
    st.subheader(f"{year} онд мөнгийг юунд зарцуулсан бэ")
    _bar_chart(by_category, "Зориулалт", f"{year}: эдийн засгийн ангиллаар, эхний 15")
    with st.expander("Ангиллын хүснэгт (код, нийтэлсэн дүн)"):
        _show_table(by_category)

    st.subheader(f"{year} оны тайлагналт")
    _show_table(_table("report_status", year, path, stamp))
    st.subheader(f"{year} оны зарлага биш гүйлгээ")
    _show_table(_table("non_spending", year, path, stamp))


@st.cache_data(show_spinner="Жагсаалтыг бэлтгэж байна…")
def _review(name: str, year: int | None, path: str, stamp: int):
    """A review list, cached until the index file changes (the model is fitted once, a few seconds)."""
    with closing(connect_readonly(Path(path))) as connection:
        function = getattr(review, name)
        return function(connection) if year is None else function(connection, year)


def plain(text: str) -> str:
    """Published text (descriptions, names) as plain text in Markdown: no bold, links or headings by accident."""
    return re.sub(r"([*_#`\[\]<>|])", r"\\\1", to_markdown(text))


def _show_items(items: list[review.ReviewItem]) -> None:
    for item in items:
        with st.expander(item.title):
            for line in item.lines:  # describe() indents a line that belongs to the one above it
                st.markdown(("    - " if line.startswith("  ") else "- ") + plain(line.strip()))
            if item.source:
                st.markdown(f"[Эх сурвалж — Шилэн данс]({item.source})")
            for number, source in enumerate(item.related_sources, 2):
                st.markdown(f"[Эх сурвалж {number} — Шилэн данс]({source})")


def review_tab() -> None:
    path = str(index_path())
    stamp = index_path().stat().st_mtime_ns
    st.info(review.INTRO)

    st.subheader("Тайлагналт дутуу байж болзошгүй байгууллагууд")
    st.caption("Төсвийн гүйцэтгэлийн тайланд (маягт 1590) их зардал байгаа ч Шилэн дансны гүйлгээний тайланд "
               "(маягт 1116) харагдахгүй, тайлангүй сар, сар бүрийн төлбөр алга болсон сар. " + DISCLAIMER)
    with closing(connect_readonly(index_path())) as connection:
        years = overview.years(connection)
    choice = st.selectbox("Он", ["Бүх он", *years], key="review_year")
    gaps = _review("reporting_gaps", None if choice == "Бүх он" else int(choice), path, stamp)
    st.caption(f"{len(gaps)} байгууллага-жил. Хамгийн их мөнгөтэй нь эхэнд.")
    _show_items(gaps[:30])
    if len(gaps) > 30:
        st.caption("Эхний 30-ыг харуулав. Бүгдийг `python -m budget_rag completeness` командаар харна.")

    st.subheader("Дүн нь алдаатай байж болзошгүй гүйлгээ")
    st.caption("Шилэн дансанд нийтэлснээр нь тоолдог боловч бүхэл салбарын, эсвэл төлсөн байгууллагын жилийн бүх "
               "төсвөөс их тул бичилтийн алдаа байж болзошгүй.")
    _show_items(_review("doubtful_payments", None, path, stamp))

    st.subheader("Бусдаас ялгаатай гүйлгээ (машин сургалт)")
    st.caption(review.ML_NOTE)
    _show_items(_review("unusual_payments", None, path, stamp))

    st.subheader("Ижил дүнтэй төлбөрийн хосыг нягтлах")
    st.caption("Долоо хоногийн доторх гүйлгээнээс тушаалын дугаарын бичлэг өөр боловч бусад утга нь таарсан "
               "хосыг харуулав. Хос бүрийг баримттай тулгаж нягтална.")
    repeats, pair_count = _review("repeat_variant_payments", None, path, stamp)
    st.caption(f"{pair_count:,} хос олдов. Дүнгээр эрэмбэлж эхний 10 хүртэлхийг харуулав.")
    _show_items(repeats)

    st.subheader("Худалдан авалтын дээд хязгаараас яг доогуур, хувааж төлсөн байж болзошгүй")
    st.caption(review.CEILING_NOTE)
    items, summary = _review("ceiling_payments", None, path, stamp)
    st.caption(summary)
    _show_items(items)


def sidebar(settings: Settings) -> None:
    with st.sidebar:
        st.markdown("### Энэ туслах юу хийдэг вэ")
        st.markdown(
            "- Яамны багцын (соёл, спорт, аялал жуулчлал, залуучууд, харьяа байгууллагууд) төсөв, Шилэн дансны "
            "төлбөрийн талаар асуултад эх сурвалжтай хариулна.\n"
            "- Тоог эх сурвалжаас нь шууд тооцдог, хиймэл оюун тоо зохиохгүй.\n"
            "- Мэдээлэл байхгүй бол «Энэ талаарх мэдээлэл одоогийн санд алга» гэж хэлнэ."
        )
        st.markdown("### Анхааруулга")
        # Two lines only (owner, 2026-12-11): the Google and question-count notes were cut as too long.
        st.caption("Тоо, нэрийг эх сурвалжтай нь тулгана уу. Шилэн дансанд 5 сая төгрөгөөс дээш төлбөрийг л "
                   "заавал тайлагнадаг, цалин ордоггүй.")
        st.caption("Хувийн мэдээллээ бүү бичнэ үү.")
        if st.query_params.get("usage"):  # the owner's view: ?usage=1 (counts only, nothing personal)
            with st.expander("Хэрэглээ (өдрөөр)", expanded=True):
                counts = usage.daily(days=30)
                if counts:
                    st.dataframe(pd.DataFrame(counts), hide_index=True)
                    kinds = usage.kinds(days=30)
                    for key, title in (("topics", "Асуултын төрөл"), ("needs", "Хариулаагүй асуулт юу хүссэн"),
                                       ("years", "Асуусан он")):
                        if kinds[key]:
                            st.caption(title)
                            st.dataframe(pd.DataFrame(kinds[key]), hide_index=True)
                else:
                    st.caption("Одоогоор тоолсон асуулт алга (сервер дахин эхлэхэд тоо арилна).")
            with st.expander("Хариултын үнэлгээ · сүүлийн 30 хоног"):
                likes = usage.like_statistics(days=30)
                if likes["days"]:
                    st.metric("Нийт 👍", sum(row["Таалагдсан"] for row in likes["days"]))
                    st.dataframe(pd.DataFrame(likes["days"]), hide_index=True)
                    st.caption("Хариултын төрлөөр")
                    st.dataframe(pd.DataFrame(likes["topics"]), hide_index=True)
                else:
                    st.caption("Одоогоор үнэлгээ бүртгэгдээгүй.")
        if st.session_state.get("messages") and st.button("Чатыг цэвэрлэх"):
            st.session_state["messages"] = []
            st.session_state.pop("conversation", None)
            st.session_state.pop("pending", None)
            st.rerun()


def main() -> None:
    st.set_page_config(page_title="Яамны төсвийн туслах", page_icon="📊", layout="wide")
    st.title(TITLE)
    load_secrets()
    follow_index_embedding(index_path())
    settings = Settings.load()
    sidebar(settings)
    if not index_path().is_file():
        st.error(f"Индекс олдсонгүй ({index_path()}). `python -m budget_rag ingest`-ийг ажиллуулна уу.")
        return
    chat, summary, check = st.tabs(["Асуулт хариулт", "Тойм", "Нягтлах"])
    with chat:
        chat_tab(settings)
    with summary:
        overview_tab()
    with check:
        review_tab()
