"""Streamlit web app: Chat (questions answered with sources) and Overview (fixed figures).

Run from the repository root:  streamlit run streamlit_app.py
The app only reads the index (data/index/budget_rag.sqlite3, or BUDGET_RAG_INDEX); build it with
`python -m budget_rag ingest`. Numbers come from answer.py / overview.py, never from the LLM.
"""
from __future__ import annotations

import os
import re
from contextlib import closing
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from . import overview
from .answer import answer_layers
from .config import INDEX_PATH, PUBLIC_INDEX_PATH, Settings
from .db import connect_readonly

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


SECRET_SETTINGS = ("LLM_PROVIDER", "LLM_MODEL", "GEMINI_API_KEY", "TOP_K")


def load_secrets() -> None:
    """On Streamlit hosting the settings come from the app's Secrets instead of .env."""
    try:
        secrets = {key: str(st.secrets[key]) for key in SECRET_SETTINGS if key in st.secrets}
    except Exception:  # no secrets file: running locally with .env
        return
    for key, value in secrets.items():
        os.environ.setdefault(key, value)


def to_markdown(text: str) -> str:
    """Answers break lines with a single newline, which Markdown would join into one paragraph;
    '$' and '~' would start a formula or strike-through."""
    text = text.replace("$", r"\$").replace("~", r"\~")
    return re.sub(r"(?<!\n)\n(?!\n)", "  \n", text)


def ask(settings: Settings, question: str) -> dict[str, object]:
    """The assistant's message: the answer in layers and how it was answered. A fresh read-only
    connection per question."""
    with closing(connect_readonly(index_path())) as connection:
        answer, route = answer_layers(connection, settings, question)
    return {"role": "assistant", "text": answer.short, "note": answer.note, "sources": answer.sources,
            "details": answer.details, "route": ROUTE_LABELS.get(route.kind, "")}


def _show_message(message: dict[str, object]) -> None:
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


def chat_tab(settings: Settings) -> None:
    messages: list[dict[str, object]] = st.session_state.setdefault("messages", [])
    history = st.container()  # new messages go above the input box
    with history:
        if not messages:
            st.write("Яамны төсөв, зарцуулалт, нэр томьёоны талаар асуугаарай. Жишээ:")
            for example in EXAMPLES:
                if st.button(example, key=f"example:{example}"):
                    st.session_state["pending"] = example
        for message in messages:
            _show_message(message)
    typed = st.chat_input("Асуултаа бичнэ үү (кирилл эсвэл латин үсгээр)", max_chars=MAX_QUESTION)
    question = typed or st.session_state.pop("pending", None)
    if not question:
        return
    with history:
        user = {"role": "user", "text": question}
        _show_message(user)
        with st.chat_message("assistant"), st.spinner("Хариу бэлдэж байна…"):
            try:
                reply = ask(settings, question)
            except RuntimeError as error:  # missing or outdated index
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
        st.caption("Эх сурвалж: " + "; ".join(table.sources))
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
    frame["Дүн (тэрбум ₮)"] = (frame["Нийтэлсэн дүн (сая ₮)"] - frame["Үүнээс алдаатай байж болзошгүй"]) / 1000
    chart = alt.Chart(frame, title=title).mark_bar(color=BAR_COLOR, size=18, cornerRadiusEnd=4).encode(
        x=alt.X("Дүн (тэрбум ₮):Q", title="тэрбум төгрөг"),
        y=alt.Y(f"{label}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=1000)),  # never cut a name
        tooltip=[alt.Tooltip(f"{label}:N"), alt.Tooltip("Дүн (тэрбум ₮):Q", format=",.2f"),
                 alt.Tooltip("Гүйлгээ:Q")],
    ).properties(height=26 * len(frame) + 40)
    st.altair_chart(chart, width="stretch")
    if (frame["Үүнээс алдаатай байж болзошгүй"] > 0).any():
        st.caption("Графикт алдаатай байж болзошгүй дүнг хассан; хүснэгтэд Шилэн дансанд нийтэлснээр нь байна.")


def overview_tab() -> None:
    path = str(index_path())
    stamp = index_path().stat().st_mtime_ns
    figures = _table("key_figures", None, path, stamp)
    if figures:
        _show_figures(figures)
    st.subheader("Яамны 2026 оны төсөв")
    _show_table(_table("ministry_budget", 2026, path, stamp))

    st.subheader("Шилэн дансанд тайлагнасан төлбөр, оноор")
    _show_table(_table("payments_by_year", None, path, stamp))

    with closing(connect_readonly(index_path())) as connection:
        years = overview.years(connection)
    if not years:
        return
    year = st.selectbox("Он сонгох", years, index=min(1, len(years) - 1))  # the last full year by default
    by_payer = _table("payments_by_payer", year, path, stamp)
    st.subheader(f"{year} онд хэн хэдийг төлсөн бэ")
    _bar_chart(by_payer, "Төлсөн байгууллага", f"{year}: хамгийн их төлбөр хийсэн 15 байгууллага")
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


def sidebar(settings: Settings) -> None:
    with st.sidebar:
        st.markdown("### Энэ туслах юу хийдэг вэ")
        st.markdown(
            "- Яамны багцын (соёл, спорт, аялал жуулчлал, залуучууд, харьяа байгууллагууд) төсөв, Шилэн дансны "
            "төлбөрийн талаар асуултад эх сурвалжтай хариулна.\n"
            "- Тоог эх сурвалжаас нь шууд тооцдог; хиймэл оюун тоо зохиохгүй.\n"
            "- Мэдээлэл байхгүй бол «Энэ талаарх мэдээлэл одоогийн санд алга» гэж хэлнэ."
        )
        st.markdown("### Анхааруулга")
        st.caption("Туршилтын хувилбар. Тоо, нэрийг эх сурвалжтай нь тулгана уу. Шилэн дансанд 5 сая төгрөгөөс "
                   "дээш төлбөрийг л заавал тайлагнадаг, цалин ордоггүй.")
        if settings.llm_provider == "gemini":
            st.caption(f"Баримтаас хариулах үед асуулт тань Google-ийн {settings.llm_model} загвар руу илгээгдэнэ "
                       "(үнэгүй хувилбарт Google өгөгдлийг ашиглаж болзошгүй). Хувийн мэдээлэл бүү бичнэ үү.")
        if st.session_state.get("messages") and st.button("Чатыг цэвэрлэх"):
            st.session_state["messages"] = []
            st.rerun()


def main() -> None:
    st.set_page_config(page_title="Яамны төсвийн туслах", page_icon="📊", layout="wide")
    st.title(TITLE)
    load_secrets()
    settings = Settings.load()
    sidebar(settings)
    if not index_path().is_file():
        st.error(f"Индекс олдсонгүй ({index_path()}). `python -m budget_rag ingest`-ийг ажиллуулна уу.")
        return
    chat, summary = st.tabs(["Асуулт хариулт", "Тойм"])
    with chat:
        chat_tab(settings)
    with summary:
        overview_tab()
