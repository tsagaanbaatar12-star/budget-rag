"""Streamlit web app: Overview (the home page: fixed figures), Chat (questions answered with sources) and Review
(what a person should check: reporting gaps, doubtful amounts, unusual payments; names of individuals hidden).

Run from the repository root:  streamlit run streamlit_app.py
The app only reads the index (data/index/budget_rag.sqlite3, or BUDGET_RAG_INDEX); build it with
`python -m budget_rag ingest`. Numbers come from answer.py / overview.py, never from the LLM.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import sqlite3
import textwrap
from contextlib import closing
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from . import overview, review, usage
from .answer import NO_INFO
from .charts import SOURCE_HEADER, Chart, view_request
from .conversation import ConversationContext, answer_turn
from .config import INDEX_PATH, PUBLIC_INDEX_PATH, Settings
from .completeness import DISCLAIMER
from .db import connect_readonly
from .sql_common import PaymentRanking, _readable
from .transliteration import is_latin
from .verification import RowClaim

LOGGER = logging.getLogger(__name__)
TITLE = "Төсвийн туслах"
SUBTITLE = "Соёл, спорт, аялал жуулчлал, залуучуудын яам болон харьяа байгууллагууд"
MASCOT = Path(__file__).resolve().parent / "assets" / "mascot.svg"  # the only decoration in the app
HOME, ASK, REVIEW = "Тойм", "AI-с асуух", "Нягтлах"  # the tabs, in order: the app opens on the budget itself
# One centered column for the three tabs, so the title, the chat and the tables line up. In pixels: as wide as the
# tables were beside the open sidebar, and short enough a line to read in the chat. A phone uses its whole width.
PAGE_WIDTH = 960
MAX_QUESTION = 500  # characters; keeps one question from using up the free LLM quota
BAR_COLOR = "#2370cd"
# Each one is checked to reach its kind of answer without an LLM (tests/test_webapp.py on the published index).
EXAMPLES = (
    "Яамны 2026 оны төсөв хэд вэ?",
    "Яамны 2024, 2025, 2026 оны нийт төсвийг оноор харьцуулж графикаар харуул",
    "Төсвийн хязгаар гэж юу вэ?",
)
MORE_EXAMPLES = (
    "2025 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?",
    "Яам болон харьяа байгууллагууд 2025 онд юунд хамгийн их мөнгө зарцуулсан бэ?",
    "Улсын төсвийн гол бүрдүүлэгчид хэн бэ?",
    "Таны санд ямар мэдээлэл байна?",
)
TYPING_GUIDE = "Кирилл эсвэл латинаар бичиж болно. Хувийн мэдээллээ бүү бичнэ үү."
ANSWER_FAILED = "Уучлаарай, одоогоор хариу бэлдэж чадсангүй. Түр хүлээгээд дахин асууна уу."
LIST_FAILED = "Мэдээллийг ачаалж чадсангүй. Түр хүлээгээд хуудсаа дахин нээнэ үү."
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


@st.cache_data(show_spinner=False, max_entries=4)
def _index_models(path: Path, stamp: int) -> list[str]:
    """Read the embedding metadata once for each version of the index."""
    with closing(connect_readonly(path)) as connection:
        return [row[0] for row in connection.execute("SELECT DISTINCT embedding_model FROM evidence_chunks")]


def follow_index_embedding(path: Path) -> None:
    """The index decides which embedding model reads the questions (2026-12-11: gemini-embedding-001), so
    publishing a new index needs no change in the Secrets. A model named in the Secrets still wins; a wrong
    one is reported by `retrieval.rank` instead of answering every document question "санд алга"."""
    try:
        models = _index_models(path, path.stat().st_mtime_ns)
    except (OSError, RuntimeError, sqlite3.Error):  # no index or an old one: main() and the answers say so
        return
    if len(models) == 1:
        os.environ.setdefault("EMBEDDING_PROVIDER", "gemini" if models[0].startswith("gemini-") else "local")
        os.environ.setdefault("EMBEDDING_MODEL", models[0])


def to_markdown(text: str) -> str:
    """Answers break lines with a single newline, which Markdown would join into one paragraph;
    '$' and '~' would start a formula or strike-through."""
    text = text.replace("$", r"\$").replace("~", r"\~")
    # a line right after a list would become part of its last item
    text = re.sub(r"^([ ]*(?:-|\d+\.) .*)\n(?=[^\s])(?!(?:-|\d+\.) )", r"\1\n\n", text, flags=re.M)
    return re.sub(r"(?<!\n)\n(?!\n)", "  \n", text)


def _explain(text: str) -> None:
    """A secondary line that still has to be read (a limit, what a list is): darker than st.caption's grey."""
    st.markdown(f":gray[{text}]")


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
            "charts": answer.charts, "view": answer.view, "claims": answer.claims, "parts": answer.parts,
            "partial": answer.partially_answered, "payment_ranking": answer.payment_ranking,
            "_like_kind": (route.kind, answer.topic), "_conversation": next_context}


def _how(kind: str, written_by: str) -> str:
    """The grey line under an answer: where it came from, and that AI wrote the text, without the model's name
    (owner, 2026-12-11: model names mean nothing to citizens)."""
    label = ROUTE_LABELS.get(kind, "")
    if written_by:
        label = (label + ", " if label else "") + "тайлбарыг хиймэл оюун бичив"
    return label


def reshow_last(messages: list[dict[str, object]], view: str) -> dict[str, object]:
    """"Хүснэгтээр харуул" alone: the last answer's own figures again, opened that way. Nothing is calculated again."""
    last = next((m for m in reversed(messages) if m["role"] == "assistant"), None)  # the answer just above, no older one
    if last is None or not last.get("charts"):
        return {"role": "assistant", "text": "Харуулах график, хүснэгт одоогийн хариултад алга. Эхлээд хоорондоо "
                "харьцуулах дүнтэй асуулт асууна уу (жишээ нь «Яамны 2024, 2025, 2026 оны нийт төсвийг оноор харьцуул»)."}
    return {"role": "assistant", "text": "Өмнөх хариултын дүнг эндээс харна уу:", "charts": last["charts"], "view": view,
            "sources": last.get("sources", ())}


def _like_answer(index: int) -> None:
    message = st.session_state["messages"][index]
    if message.get("_liked"):
        return
    route, topic = message["_like_kind"]
    message["_liked"] = usage.record_like(route, topic)
    message["_like_failed"] = not message["_liked"]


AVATARS = {"user": ":material/person:", "assistant": ":material/account_balance_wallet:"}
VISIBLE_SOURCES = 3  # the rest are one click away


def answer_blocks(text: str) -> list[tuple[str, str]]:
    """The answer cut into (kind, text) at the marks the fixed answers themselves put at the start of a line, in
    their own order and with nothing left out: "warning" (⚠), "note" (ℹ), "missing" (rule 3's sentence), "text".
    A list right under a marked line stays with it."""
    blocks: list[tuple[str, str]] = []
    for line in text.split("\n"):
        kind = ("warning" if line.startswith("⚠ ") else "note" if line.startswith("ℹ ")
                else "missing" if line.startswith(NO_INFO) else "text")
        if blocks and kind == "text" and (blocks[-1][0] == "text" or re.match(r"\s*(?:-|\d+\.) ", line)):
            blocks[-1] = (blocks[-1][0], f"{blocks[-1][1]}\n{line}")
        else:
            blocks.append((kind, line))
    return [(kind, block.strip("\n")) for kind, block in blocks if block.strip()]


def _show_text(text: str) -> None:
    """The answer's words: what changes the meaning of a figure (⚠, «санд алга») stands out, also without color."""
    for kind, block in answer_blocks(text):
        if kind == "warning":
            st.warning(to_markdown(block.removeprefix("⚠ ")), icon=":material/warning:")
        elif kind == "missing":
            st.info(to_markdown(block), icon=":material/search_off:")
        elif kind == "note":
            st.markdown(":material/info: " + to_markdown(block.removeprefix("ℹ ")))
        else:
            st.markdown(to_markdown(block))


def headline_figures(claims: tuple[RowClaim, ...]) -> list[tuple[str, str]]:
    """(year and law version, amount) of an answer that rests on one or two budget figures. The values are the
    verified ones of the calculation, never read back from its text. Payments are left out on purpose: their
    published total can hold amounts that may be wrong, so it is only shown with the words around it."""
    budget = [claim for claim in claims
              if claim.table in ("national_budget", "budget_facts") and claim.field == "amount_100th_mnt"]
    labels = [f"{claim.year} он · {overview.STATUS_LABELS.get(claim.version, claim.version)}" for claim in budget]
    if not 1 <= len(budget) <= 2 or len(budget) != len(claims) or len(set(labels)) != len(labels):
        return []
    return [(label, _readable(claim.value).replace("төгрөг", "₮")) for label, claim in zip(labels, budget)]


def _show_sources(sources) -> None:
    sources = list(sources or ())
    if not sources:
        return
    st.markdown("**Эх сурвалж**\n" + "\n".join(f"- {line}" for line in sources[:VISIBLE_SOURCES]))
    if len(sources) > VISIBLE_SOURCES:
        with st.expander(f"Бусад эх сурвалж ({len(sources) - VISIBLE_SOURCES})"):
            st.markdown("\n".join(f"- {line}" for line in sources[VISIBLE_SOURCES:]))


def _show_answer(text: str, charts, sources, key: str, view: str = "") -> None:
    _show_text(text)
    for number, chart in enumerate(charts or ()):
        _show_chart(chart, f"{key}-{number}", view)
    _show_sources(sources)


def _show_message(message: dict[str, object], index: int | None = None) -> None:
    """The main figure, the short answer, its sources, then the details folded ("Дэлгэрэнгүй"). A message with
    several requests shows each answer with its own charts and sources."""
    role = str(message["role"])
    with st.chat_message(role, avatar=AVATARS.get(role)):
        if role == "user":
            st.markdown(plain(str(message["text"])))
            return
        if message.get("note"):
            st.markdown(to_markdown(str(message["note"])))
        view = str(message.get("view") or "")
        if message.get("parts"):
            for number, part in enumerate(message["parts"]):
                if number:
                    st.divider()
                _show_answer(part.short, part.charts, part.sources, f"chat-{index}-{number}", view)
            if message.get("partial"):
                _explain("Асуултын зарим хэсэгт л хариулав. Үлдсэн хэсгийн мэдээлэл санд алга.")
        else:
            figures = headline_figures(message.get("claims") or ())
            for column, (label, value) in zip(st.columns(len(figures)) if figures else (), figures):
                column.metric(label, value)
            _show_answer(str(message["text"]), message.get("charts"), message.get("sources"), f"chat-{index}", view)
        ranking = message.get("payment_ranking")
        if ranking and any(ranking.recipients):
            with st.expander("Гүйлгээний задаргаа"):
                recipient = st.selectbox("Хүлээн авагч", tuple(filter(None, ranking.recipients)),
                                         index=None, key=f"payment-recipient-{index}")
                st.button("Гүйлгээг харах", key=f"payment-breakdown-{index}", disabled=not recipient,
                          on_click=_ask_payment_breakdown, args=(ranking, recipient))
        if message.get("details"):
            with st.expander("Дэлгэрэнгүй"):
                st.markdown(to_markdown(str(message["details"])))
        if message.get("route"):
            st.caption(str(message["route"]))
        if index is not None and message.get("_like_kind") and usage.usage_path() is not None:
            liked = bool(message.get("_liked"))
            st.button("Үнэлгээ хадгалагдсан" if liked else "Хариулт тустай байсан", key=f"answer-like-{index}",
                      icon=":material/check:" if liked else ":material/thumb_up:", disabled=liked, type="tertiary",
                      on_click=_like_answer, args=(index,))
            if message.get("_like_failed"):
                st.caption("Үнэлгээг хадгалж чадсангүй. Дахин дарж болно.")


LIGHT_COLOR = "#85b7d9"


def _wrapped(label: str) -> str:
    """Leave room for the chat avatar and margins even at 360 px."""
    return "\n".join(textwrap.wrap(label, 27)) or label


def _ranking_figure(points: list[dict], label_header: str) -> alt.LayerChart:
    """Place each name and value above its bar. Long labels use vertical space, never the plot's width."""
    rows = []
    top = 0
    for point in points:
        name = _wrapped(point["label"])
        value_y = top + 16 * (1 + name.count("\n")) + 5
        rows.append({**point, "name": name, "top": top, "value_y": value_y, "bar_y": value_y + 24})
        top = value_y + 44

    base = alt.Chart(pd.DataFrame(rows)).encode(
        tooltip=[alt.Tooltip("label:N", title=label_header), alt.Tooltip("text:N", title="Дүн")])
    vertical = alt.Scale(domain=[0, top], reverse=True, nice=False)
    bars = base.mark_bar(orient="horizontal", size=10, color=BAR_COLOR, cornerRadiusEnd=3).encode(
        x=alt.X("value:Q", axis=None), x2=alt.datum(0), y=alt.Y("bar_y:Q", scale=vertical, axis=None))
    # Shift a single-line label down to its value when the full name fits the container.
    names = base.transform_calculate(
        line="width > 8 * length(datum.label) ? datum.label : datum.name",
        start="width > 8 * length(datum.label) ? datum.value_y - 21 : datum.top",
    ).mark_text(align="left", baseline="top", color="currentColor", fontSize=13, lineBreak="\n", lineHeight=16).encode(
        x=alt.value(0), y=alt.Y("start:Q", scale=vertical, axis=None),
        text="line:N")
    values = base.mark_text(align="left", baseline="top", color="currentColor", fontSize=13, fontWeight="bold").encode(
        x=alt.value(0), y=alt.Y("value_y:Q", scale=vertical, axis=None), text="text:N")
    return (bars + names + values).properties(height=top).configure_view(stroke=None)


def _chart_figure(chart: Chart) -> alt.LayerChart:
    points = chart.points()
    if chart.kind == "bars":
        return _ranking_figure(points, chart.label_header)

    # Only the number belongs on each column. The unit is shared, and the tooltip keeps the full text.
    many = len(chart.series) > 1
    labels = [row.label for row in chart.rows]
    base = alt.Chart(pd.DataFrame(points)).encode(
        x=alt.X("label:N", sort=labels, title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("value:Q", title=None, axis=alt.Axis(tickCount=5)),
        color=alt.Color("series:N", title=None, sort=list(chart.series),
                        legend=alt.Legend(orient="bottom", columns=1) if many else None,
                        scale=alt.Scale(domain=list(chart.series), range=[LIGHT_COLOR, BAR_COLOR] if many else [BAR_COLOR])),
        tooltip=[alt.Tooltip("label:N", title=chart.label_header), alt.Tooltip("series:N", title="Үзүүлэлт"),
                 alt.Tooltip("text:N", title="Дүн")],
        **({"xOffset": alt.XOffset("series:N", sort=list(chart.series))} if many else {}))
    bars = base.mark_bar(cornerRadiusEnd=3)
    # When a slot is too narrow for its digits, keep the numbers available in the tooltip and table.
    slot_count = len(labels) * len(chart.series)
    numbers = base.mark_text(dy=-8, fontSize=11).encode(
        text=alt.Text("value:Q", format=",.1f"), color=alt.value("currentColor"),
        opacity=alt.condition(f"width >= {slot_count} * (6 * length(format(datum.value, ',.1f')) + 4)",
                              alt.value(1), alt.value(0)))
    return (bars + numbers).properties(height=250)


def _show_chart(chart: Chart, key: str, view: str = "") -> None:
    """Use the same verified rows for both views, leading with the requested one."""
    st.markdown(f"**{chart.title}**")
    st.caption(" · ".join(filter(None, [chart.subtitle, chart.unit_label])))
    for note in chart.notes:
        st.caption(note)
    if view != "table":
        st.altair_chart(_chart_figure(chart), width="stretch", key=f"{key}-figure")
    with st.expander("Хүснэгтээр харах", expanded=view in ("table", "both")):
        rows = chart.table()
        if not chart.has_sources:
            for row in rows:
                row.pop(SOURCE_HEADER)
        _responsive_table(rows, key, link_column=SOURCE_HEADER if chart.has_sources else None, chart=chart)
        st.caption(f"Эх сурвалж: {chart.source}. Хүснэгт, график хоёр дээрх хариултын нэг үр дүнгээс гарсан.")
    if view == "table":
        with st.expander("Графикаар харах"):
            st.altair_chart(_chart_figure(chart), width="stretch", key=f"{key}-figure")


def _ask_example(question: str) -> None:
    st.session_state["pending"] = question


def _ask_payment_breakdown(ranking: PaymentRanking, recipient: str) -> None:
    year = ranking.scope.year
    context = ConversationContext((year,) if year else (), payment_ranking=ranking, payment_recipient=recipient)
    st.session_state["pending_payment"] = (f"«{recipient}» хүлээн авагчийн гүйлгээний задаргааг харуул.", context)


def clear_chat() -> None:
    """A new conversation: the messages, the typed context of follow-ups and a question still waiting."""
    st.session_state["messages"] = []
    st.session_state.pop("conversation", None)
    st.session_state.pop("pending", None)
    st.session_state.pop("pending_payment", None)


def _show_start() -> None:
    """Under the question box before the first question: examples, and what the answers are made from."""
    st.markdown("**Жишээ асуулт**")
    for example in EXAMPLES:
        st.button(example, key=f"example:{example}", width="stretch", on_click=_ask_example, args=(example,))
    with st.expander("Бусад жишээ асуулт"):
        for example in MORE_EXAMPLES:
            st.button(example, key=f"example:{example}", width="stretch", on_click=_ask_example, args=(example,))
    with st.expander("Ямар мэдээлэлд тулгуурладаг вэ?"):
        st.markdown(
            "- Улсын төсвийн тухай хууль, тодотгол\n"
            "- Шилэн дансны төлбөрийн болон төсвийн гүйцэтгэлийн тайлан\n"
            "- Хөрөнгө оруулалтын төслийн жагсаалт, аудитын тайлан, холбогдох хууль, бодлого\n"
            "- Төсвийн нэр томьёоны тайлбар\n\n"
            "Аль оны мэдээлэл байгааг «Таны санд ямар мэдээлэл байна?» гэж асууж болно.")


def chat_tab(settings: Settings) -> None:
    """First the conversation, then the question box under it (at the top while there is no conversation)."""
    messages: list[dict[str, object]] = st.session_state.setdefault("messages", [])
    history = st.container()
    with history:
        for index, message in enumerate(messages):
            _show_message(message, index)
    typed = st.chat_input("Асуултаа бичээрэй", key="question", max_chars=MAX_QUESTION)
    pending_payment = st.session_state.pop("pending_payment", None)
    context = st.session_state.get("conversation")
    if pending_payment and not typed:
        question, context = pending_payment
    else:
        question = typed or st.session_state.pop("pending", None)
    below = st.empty()  # left empty while an answer is prepared, so the examples disappear at once
    if not question:
        with below.container():
            _explain(TYPING_GUIDE)
            if messages:
                st.button("Чатыг цэвэрлэх", key="clear-chat", icon=":material/add_comment:", on_click=clear_chat,
                          help="Энэ ярианы асуулт, хариултыг арилгаад шинээр эхэлнэ")
            else:
                _show_start()
        return
    with history:
        user = {"role": "user", "text": question}
        _show_message(user)
        asked, view = view_request(question)
        with st.chat_message("assistant", avatar=AVATARS["assistant"]), st.spinner("Хариу бэлдэж байна…"):
            try:
                reply = reshow_last(messages, view) if view and not asked else ask(settings, question, context=context)
                if "_conversation" in reply:  # showing the last answer again leaves the context as it was
                    st.session_state["conversation"] = reply.pop("_conversation")
            except (RuntimeError, sqlite3.Error):  # missing or outdated index: the reason is for the server's log
                LOGGER.exception("Хариулт бэлдэж чадсангүй")
                usage.record("none", usage.ERROR)
                reply = {"role": "assistant", "text": ANSWER_FAILED}
        messages.extend([user, reply])
        st.rerun()


@st.cache_data(show_spinner=False)
def _table(name: str, year: int | None, path: str, stamp: int) -> overview.Table | list[overview.Figure] | list[int]:
    """An overview table (or the headline figures), cached until the index file changes (`stamp`)."""
    with closing(connect_readonly(Path(path))) as connection:
        function = getattr(overview, name)
        return function(connection) if year is None else function(connection, year)


def _responsive_table(rows: list[dict], key: str, *, link_column: str | None = None,
                      chart: Chart | None = None) -> None:
    """Keep sorting and downloads. A selected row can also be read vertically on a narrow screen."""
    frame = pd.DataFrame(rows)
    if key.startswith("report_status-"):
        # These two columns contain only fixed filing states and counts. Wrap the state label on phones.
        st.table(frame, hide_index=True, border="horizontal")
        return

    config = {}
    # Show the key and the main amount together first. The original headers stay in the row reader.
    short = {"Нийт (тэрбум ₮)": "Нийт, тэрбум ₮",
             "Тайлагнасан төлбөр (тэрбум ₮)": "Төлбөр, тэрбум ₮",
             overview.PUBLISHED: "Нийтэлсэн, сая ₮"}
    if chart:
        # The chart caption carries the shared unit. Keep both law versions in view at 360 px.
        for header, series in zip(frame.columns[1:], chart.series):
            if chart.kind == "bars" and len(chart.series) == 1:
                short[header] = "Хувь" if chart.unit_label == "%" else "Дүн"
            else:
                short[header] = {"Анх баталсан хууль": "Анхны", "Тодотгосон хууль": "Тодотгосон",
                                 "Батлагдсан төсөв": "Төсөв", "Зарцуулсан": "Зарлага"}.get(series, series)
        st.caption(f"Дүнгийн нэгж · {chart.unit_label}")
    order = list(frame)
    for name in frame:
        if name == link_column:
            config[name] = st.column_config.LinkColumn(display_text="Нээх")
        elif name == "Он":
            config[name] = st.column_config.TextColumn(width=52, pinned=True)
        elif chart and name == chart.label_header:
            config[name] = st.column_config.TextColumn(width=113)
        elif name in ("Төлөв", "Төлсөн байгууллага", "Зориулалт"):
            config[name] = st.column_config.TextColumn(width=155)
        elif pd.api.types.is_float_dtype(frame[name]):
            if not chart and name in short:
                order.remove(name)
                order.insert(1, name)
            width = {"Анхны": 63, "Тодотгосон": 90, "Хувь": 90, "Дүн": 90,
                     "Төсөв": 74, "Зарлага": 79}.get(short.get(name))
            config[name] = st.column_config.NumberColumn(
                short.get(name), help=name, width=width, format="%.1f" if chart or "тэрбум" in name else "localized")

    st.caption("Мөрийг бүтнээр нь унших бол зүүн талын нүдийг сонгоорой.")
    selection = st.dataframe(frame, hide_index=True, column_order=order, column_config=config, width="stretch",
                             on_select="rerun", selection_mode="single-row", placeholder="—", key=f"rows-{key}")
    if not selection.selection.rows or not 0 <= selection.selection.rows[0] < len(rows):
        return
    row = rows[selection.selection.rows[0]]
    with st.container(border=True):
        for name, value in row.items():
            if name == link_column and str(value).startswith(("https://", "http://")):
                st.link_button(f"{name} нээх", str(value))
                continue
            if value is None or value == "":
                text = "—"
            elif isinstance(value, float):
                text = f"{value:,.1f}"
            else:
                text = plain(str(value))
            st.markdown(f"**{plain(name)}**　{text}")


def _show_table(table: overview.Table, key: str, *, link_column: str | None = None) -> None:
    if not table.rows:
        st.info(NO_INFO)
        return
    _responsive_table(table.rows, key, link_column=link_column)
    for note in table.notes:
        st.caption(note)
    if table.sources:
        st.caption("Эх сурвалж: " + ", ".join(table.sources))
    if table.details:
        with st.expander(table.details.title or "Дэлгэрэнгүй"):
            _show_table(table.details, f"{key}-details")


def _show_figure(figure: overview.Figure) -> None:
    st.metric(figure.label, figure.value)
    st.markdown(figure.note[:1].upper() + figure.note[1:] + ".")


def _bar_chart(table: overview.Table, label: str, top: int = 15) -> None:
    """Same published top rows and same exclusions as the overview table, ordered by the plotted value."""
    if not table.rows:
        st.info(NO_INFO)
        return
    rows = table.rows[:top]
    points = []
    for row in rows:
        value = (row[overview.PUBLISHED] - row[overview.DOUBTFUL]) / 1000
        amount = f"{value:,.2f} тэрбум ₮" if abs(value) >= 1 else f"{value * 1000:,.1f} сая ₮"
        points.append({"label": row[label], "value": value, "text": f"{amount} · {row[overview.COUNT]:,} төлбөр"})
    points.sort(key=lambda point: point["value"], reverse=True)
    st.caption(overview.FORM_1116_NOTE)
    if len(points) > 5 and not st.toggle(f"Эхний {len(points)} мөрийг харуулах", key=f"more-{label}"):
        points = points[:5]
    if any(row[overview.DOUBTFUL] > 0 for row in rows):
        st.caption("Графикт ⚠ бичилтийн алдаа бололтой дүнг хассан. Хүснэгтэд Шилэн дансанд бичигдсэнээр нь байна.")
    st.altair_chart(_ranking_figure(points, label), width="stretch")


def _budget_chart(table: overview.Table) -> None:
    """Stacked bars per year: current and capital spending in the law in force."""
    rows = [row for row in table.rows if overview.FINAL in row["Хууль"]]
    frame = pd.DataFrame([{"Он": row["Он"], "Зардал": kind, "Тэрбум ₮": row[f"{kind} (тэрбум ₮)"]}
                          for row in rows for kind in ("Урсгал", "Хөрөнгө оруулалт") if row[f"{kind} (тэрбум ₮)"] is not None])
    if frame.empty:
        return
    # Use the middle of each stacked segment for its label. The amount itself comes from the table.
    base = alt.Chart(frame).transform_stack(
        stack="Тэрбум ₮", as_=["lower", "upper"], groupby=["Он"], sort=[alt.SortField("Зардал")]
    ).encode(
        x=alt.X("Он:N", title=None, axis=alt.Axis(labelAngle=0)),
        tooltip=["Он:N", "Зардал:N", alt.Tooltip("Тэрбум ₮:Q", format=",.1f")])
    bars = base.mark_bar(width=alt.RelativeBandSize(band=0.65)).encode(
        y=alt.Y("upper:Q", axis=None), y2="lower:Q",
        color=alt.Color("Зардал:N", title=None,
                        scale=alt.Scale(domain=["Урсгал", "Хөрөнгө оруулалт"], range=[BAR_COLOR, LIGHT_COLOR]),
                        legend=alt.Legend(orient="bottom", columns=1)))
    numbers = base.transform_calculate(mid="(datum.lower + datum.upper) / 2").mark_text(fontSize=12).encode(
        y=alt.Y("mid:Q", axis=None), text=alt.Text("Тэрбум ₮:Q", format=",.1f"),
        color=alt.condition(alt.datum["Зардал"] == "Урсгал", alt.value("white"), alt.value("#172F4B")),
        opacity=alt.condition("abs(scale('y', datum.upper) - scale('y', datum.lower)) > 18",
                              alt.value(1), alt.value(0)))
    # The year's whole budget above its column, from the table's own total (the parts are rounded).
    totals = alt.Chart(pd.DataFrame([{"Он": row["Он"], "Нийт": row["Нийт (тэрбум ₮)"]} for row in rows
                                     if row["Нийт (тэрбум ₮)"] is not None])).mark_text(
        dy=-9, fontSize=13, fontWeight="bold", color="currentColor").encode(
        x="Он:N", y=alt.Y("Нийт:Q", axis=None), text=alt.Text("Нийт:Q", format=",.1f"))
    st.altair_chart((bars + numbers + totals).properties(height=280), width="stretch")


BUDGET_YEAR = 2026  # the year whose budget heads the Overview
BY_PAYER, BY_PURPOSE, REPORTING, NOT_SPENDING = "Байгууллагаар", "Зориулалтаар", "Тайлагналт", "Зарлага биш гүйлгээ"


def overview_tab() -> None:
    """Two parts that must not be mixed up: the budget in the law, then the payments reported to Shilendans.
    Each starts with its main figures and a chart; the tables behind them are folded."""
    path = str(index_path())
    stamp = index_path().stat().st_mtime_ns
    figures = {figure.kind: figure for figure in _table("key_figures", None, path, stamp)}
    _budget_part(figures, path, stamp)
    st.divider()
    _payments_part(figures, path, stamp)


def _budget_part(figures: dict[str, overview.Figure], path: str, stamp: int) -> None:
    st.subheader("Яамны төсөв хэд вэ?", anchor=False)
    shown = [figures[kind] for kind in ("budget", "share", "next") if kind in figures]
    for column, figure in zip(st.columns(len(shown)) if shown else (), shown):
        with column.container(border=True, height="stretch"):
            _show_figure(figure)
    by_status = _table("ministry_budget", BUDGET_YEAR, path, stamp)
    by_law = _table("budget_by_year", None, path, stamp)
    if not shown and not by_status.rows and not by_law.rows:
        st.info(NO_INFO)
        return
    if by_law.rows:
        st.subheader("Төсөв жил бүр хэрхэн өөрчлөгдсөн бэ?", anchor=False)
        _explain("**Урсгал** нь цалин, халаалт зэрэг өдөр тутмын зардал. **Хөрөнгө оруулалт** нь барилга, тоног "
                 "төхөөрөмж зэрэг. Жил бүрийн төсвийн хуулийн эцсийн хувилбар, үнийн өсөлтийг тооцоогүй. Тэрбум төгрөгөөр.")
        _budget_chart(by_law)
        st.caption("Эх сурвалж: " + ", ".join(by_law.sources))
        with st.expander("Оноор харьцуулсан хүснэгт"):
            _show_table(by_law, "by-law")
    if by_status.rows:
        with st.expander(f"{BUDGET_YEAR} оны төсөв, хязгаараас тодотгосон хууль хүртэл"):
            _show_table(by_status, "ministry_budget")


def _payments_part(figures: dict[str, overview.Figure], path: str, stamp: int) -> None:
    st.subheader("Мөнгийг хэн, юунд зарцуулсан бэ?", anchor=False)
    st.info("Шилэн дансанд тайлагнасан төлбөрөөр харуулав. Энэ нь төсвийн бүрэн гүйцэтгэл биш тул дээрх хуулийн "
            "төсөвтэй шууд харьцуулж болохгүй.", icon=":material/info:")
    if "payments" in figures:
        with st.container(border=True):
            _show_figure(figures["payments"])
    years = _table("years", None, path, stamp)
    if years:
        _payment_views(years, path, stamp)
    with st.expander("Тайлагнасан төлбөр жил бүрээр"):
        _show_table(_table("payments_by_year", None, path, stamp), "payments_by_year")


def _payment_views(years: list[int], path: str, stamp: int) -> None:
    """One year's payments, cut the way the reader picks; the year changes nothing outside this part."""
    if st.session_state.get("overview_year") not in years:
        st.session_state["overview_year"] = years[min(1, len(years) - 1)]
    year = st.selectbox("Төлбөрийн тайлангийн он", years, key="overview_year", width=260)
    st.session_state.setdefault("overview_view", BY_PAYER)
    view = st.segmented_control("Юуг харах вэ?", (BY_PAYER, BY_PURPOSE, REPORTING, NOT_SPENDING),
                                required=True, key="overview_view")
    if view == BY_PAYER:
        by_payer = _table("payments_by_payer", year, path, stamp)
        # "зарцуулсан", not "төлсөн": the owner read "who paid" as paying the Ministry of Finance (2026-12-11)
        st.markdown(f"#### {year} онд аль байгууллага хэдийг зарцуулсан бэ?")
        _bar_chart(by_payer, "Төлсөн байгууллага")
        with st.expander(f"Бүх {len(by_payer.rows)} байгууллагын хүснэгт"):
            _show_table(by_payer, f"payer-{year}", link_column="Шилэн данс")
    elif view == BY_PURPOSE:
        by_category = _table("payments_by_category", year, path, stamp)
        st.markdown(f"#### {year} онд мөнгийг юунд зарцуулсан бэ?")
        _bar_chart(by_category, "Зориулалт")
        with st.expander("Зориулалтын хүснэгт (код, нийтэлсэн дүн)"):
            _show_table(by_category, f"purpose-{year}")
    elif view == REPORTING:
        st.markdown(f"#### {year} оны төлбөрийн тайлан бүрэн ирсэн үү?")
        _show_table(_table("report_status", year, path, stamp), f"report_status-{year}")
    else:
        st.markdown(f"#### {year} онд зарлагад тооцоогүй гүйлгээ")
        _show_table(_table("non_spending", year, path, stamp), f"non_spending-{year}")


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
    """Who, when, how much and why on the closed line; the explanation and the source links inside."""
    for item in items:
        label = f"**{plain(item.title)}**" + (f"  \n{plain(item.summary)}" if item.summary else "")
        with st.expander(label):
            for line in item.lines:  # describe() indents a line that belongs to the one above it
                st.markdown(("    - " if line.startswith("  ") else "- ") + plain(line.strip()))
            if item.source:
                st.markdown(f"[Эх сурвалж — Шилэн данс]({item.source})")
            for number, source in enumerate(item.related_sources, 2):
                st.markdown(f"[Эх сурвалж {number} — Шилэн данс]({source})")


PAGE = 10  # reporting gaps shown at first, and added by each click


def _show_more() -> None:
    st.session_state["review_shown"] = st.session_state.get("review_shown", PAGE) + PAGE


def _first_page() -> None:
    st.session_state["review_shown"] = PAGE


def _load_review(name: str, year: int | None = None):
    """The list, or None after saying that it could not be read (never shown as "nothing to review")."""
    path = index_path()
    try:
        return _review(name, year, str(path), path.stat().st_mtime_ns)
    except (RuntimeError, ValueError, OSError, sqlite3.Error):
        LOGGER.exception("«%s» жагсаалтыг бэлтгэж чадсангүй", name)
        st.error(LIST_FAILED, icon=":material/error:")
        return None


def _nothing_found(name: str, year: int | None = None) -> None:
    """Why a list is empty: no data to look at, or data with nothing that meets the conditions."""
    with closing(connect_readonly(index_path())) as connection:
        known = review.has_source_rows(connection, name, year)
    if known:
        st.info("Сонгосон нөхцөлд нягтлах мөр олдсонгүй. Энэ нь зөвхөн санд байгаа мэдээллээр шалгасан дүн бөгөөд "
                "бүх зүйл зөв гэсэн баталгаа биш.", icon=":material/info:")
    else:
        st.warning(f"{NO_INFO}. Мэдээлэл дутуу тул нягтлах зүйл байгаа эсэхийг хэлэх боломжгүй.",
                   icon=":material/search_off:")


def _review_reporting() -> None:
    _explain("Төсвийн гүйцэтгэлийн тайланд зардал байгаа ч төлбөрийн тайланд нь харагдахгүй, зарим сарын тайлан "
             "алга, эсвэл сар бүрийн төлбөр тасарсан байгууллагууд. " + DISCLAIMER)
    path = index_path()
    years = _table("years", None, str(path), path.stat().st_mtime_ns)
    if st.session_state.get("review_year", "Бүх он") not in ["Бүх он", *years]:
        st.session_state["review_year"] = "Бүх он"
        _first_page()
    choice = st.selectbox("Тайлангийн он (зөвхөн энэ жагсаалтад)", ["Бүх он", *years], key="review_year",
                          on_change=_first_page, width=320)
    year = None if choice == "Бүх он" else int(choice)
    gaps = _load_review("reporting_gaps", year)
    if gaps is None:
        return
    if not gaps:
        _nothing_found("reporting_gaps", year)
        return
    shown = min(st.session_state.get("review_shown", PAGE), len(gaps))
    st.markdown(f"**Нийт {len(gaps)} мөр.** Нэг мөр нь нэг байгууллагын нэг он. Их дүнтэй нь эхэнд.")
    _show_items(gaps[:shown])
    st.caption(f"{len(gaps)} мөрөөс эхний {shown} харагдаж байна." if shown < len(gaps)
               else f"Бүх {len(gaps)} мөр харагдаж байна.")
    if shown < len(gaps):
        st.button(f"Дараагийн {min(PAGE, len(gaps) - shown)} мөрийг харах", key="review-more", icon=":material/expand_more:",
                  on_click=_show_more)


def _review_doubtful() -> None:
    _explain("Шилэн дансанд нийтэлснээр нь тоолдог боловч бүхэл салбарын, эсвэл төлсөн байгууллагын жилийн бүх "
             "төсвөөс их тул бичилтийн алдаа байж болзошгүй.")
    items = _load_review("doubtful_payments")
    if items:
        _show_items(items)
    elif items is not None:
        _nothing_found("doubtful_payments")


def _review_unusual() -> None:
    _explain("Төлсөн байгууллага, хүлээн авагчийнхаа ердийн төлбөрөөс хамгийн их ялгаатай эхний 20 гүйлгээ. "
             "Ялгаатай гэдэг нь буруу гэсэн үг биш. Бүх ялгаатай гүйлгээний жагсаалт биш.")
    items = _load_review("unusual_payments")
    if items:
        _show_items(items)
    elif items is not None:
        _nothing_found("unusual_payments")
    with st.expander("Эдгээрийг хэрхэн сонгосон бэ?"):
        st.markdown(plain(review.ML_NOTE))


def _review_repeats() -> None:
    _explain("Долоо хоногийн доторх гүйлгээнээс тушаалын дугаарын бичлэг өөр боловч бусад утга нь таарсан "
             "хосыг харуулав. Хос бүрийг баримттай тулгаж нягтална.")
    result = _load_review("repeat_variant_payments")
    if result is None:
        return
    repeats, pair_count = result
    if not repeats:
        _nothing_found("repeat_variant_payments")
        return
    _explain(f"{pair_count:,} хос олдов. Дүнгээр эрэмбэлж эхний 10 хүртэлхийг харуулав.")
    _show_items(repeats)


def _review_ceilings() -> None:
    _explain("Худалдан авалтын дээд хязгаараас яг доогуур, хувааж төлсөн байж болзошгүй төлбөр. " + review.CEILING_NOTE)
    result = _load_review("ceiling_payments")
    if result is None:
        return
    items, summary = result
    if not items:
        _nothing_found("ceiling_payments")
        return
    _explain(summary)
    _show_items(items)


# label on the selector -> (heading, what is drawn under it)
REVIEW_CATEGORIES = {
    "Тайлагналт": ("Тайлагналт дутуу байж болзошгүй байгууллагууд", _review_reporting),
    "Алдаатай байж болзошгүй дүн": ("Дүн нь алдаатай байж болзошгүй гүйлгээ", _review_doubtful),
    "Бусдаас ялгаатай гүйлгээ": ("Бусдаас ялгаатай гүйлгээ", _review_unusual),
    "Ижил дүнтэй төлбөр": ("Ижил дүнтэй төлбөрийн хосыг нягтлах", _review_repeats),
    "Худалдан авалт": ("Худалдан авалтын хязгаарт ойр төлбөр", _review_ceilings),
}


def review_tab() -> None:
    st.info(review.INTRO, icon=":material/fact_check:")
    st.session_state.setdefault("review_category", "Тайлагналт")
    category = st.pills("Юуг нягтлах вэ?", list(REVIEW_CATEGORIES), required=True,
                        key="review_category")
    heading, show = REVIEW_CATEGORIES[category]
    st.subheader(heading, anchor=False)
    show()


def _usage_statistics() -> None:
    """The owner's view (?usage=1): counts only, nothing personal."""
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


def sidebar() -> None:
    with st.sidebar:
        st.markdown(f"**{TITLE}**")
        st.markdown("Тоо, нэрийг эх сурвалжтай нь тулгана уу. Хувийн мэдээллээ бүү бичнэ үү.")
        with st.expander("Энэ туслахын тухай"):
            st.markdown(
                "- Яам болон харьяа байгууллагуудын төсөв, Шилэн дансны төлбөрийн талаарх асуултад эх сурвалжтай "
                "хариулна.\n"
                "- Тоог эх сурвалжаас нь шууд тооцдог, хиймэл оюун тоо зохиохгүй.\n"
                f"- Мэдээлэл байхгүй бол «{NO_INFO}» гэж хэлнэ.\n"
                "- Шилэн дансанд 5 сая төгрөгөөс дээш төлбөрийг л заавал тайлагнадаг, цалин ордоггүй.\n"
                "- Яамны албан ёсны цахим хуудас биш.")
        if st.query_params.get("usage"):
            _usage_statistics()


def _open_ask() -> None:
    st.session_state["main_tab"] = ASK


def header() -> None:
    """The mascot, the title and, outside the chat, the button that opens it."""
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        # st.image would add a full-screen button. An empty alt: a screen reader skips a decoration.
        picture = base64.b64encode(MASCOT.read_bytes()).decode()
        st.html(f'<img src="data:image/svg+xml;base64,{picture}" width="88" alt="">', width="content")
        with st.container(width="stretch", gap="xsmall"):
            st.title(TITLE, anchor=False)
            st.markdown(SUBTITLE)
        if st.session_state.get("main_tab", HOME) != ASK:
            st.button(ASK, key="open-ask", type="primary", icon=":material/chat:", on_click=_open_ask)


def main() -> None:
    # The sidebar only explains, so it starts closed; the owner's statistics (?usage=1) open it.
    st.set_page_config(page_title=TITLE, page_icon="📊", layout="wide",
                       initial_sidebar_state="expanded" if st.query_params.get("usage") else "collapsed")
    load_secrets()
    sidebar()
    with st.container(horizontal_alignment="center"), st.container(width=PAGE_WIDTH):
        header()
        if not index_path().is_file():
            LOGGER.error("Индекс олдсонгүй (%s). `python -m budget_rag ingest`-ийг ажиллуулна уу.", index_path())
            st.error("Мэдээллийн сан одоогоор бэлэн биш байна. Түр хүлээгээд дахин орно уу.", icon=":material/error:")
            return
        # Streamlit normally discards controls omitted from a rerun. Retain the filters when their
        # tab or category is hidden. Never copy a submitted question, button or feedback event.
        for key in ("overview_year", "overview_view", "review_year", "review_category"):
            if key in st.session_state:
                st.session_state[key] = st.session_state[key]
        summary, chat, check = st.tabs([HOME, ASK, REVIEW], key="main_tab", on_change="rerun")
        if summary.open:
            with summary:
                overview_tab()
        elif chat.open:
            with chat:
                follow_index_embedding(index_path())
                chat_tab(Settings.load())
        elif check.open:
            with check:
                review_tab()
