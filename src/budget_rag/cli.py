from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from .answer import answer_question
from .config import INDEX_PATH, Settings
from .db import connect
from .ingestion import ingest_all


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="budget-rag", description="Соёлын салбарын төсвийн эх сурвалжтай хайлт")
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest", help="бэлэн корпус ба бүтэцтэй хүснэгтүүдийг локал SQLite-д индексжүүлэх")
    ingest.add_argument("--limit", type=int, help="туршилтаар зөвхөн эхний N баримтын хэсгийг индексжүүлэх")
    ingest.add_argument("--index", type=Path, default=INDEX_PATH)
    ask = sub.add_parser("ask", help="нэг асуулт тавих")
    ask.add_argument("question")
    ask.add_argument("--verbose", action="store_true", help="хайлтын оноо болон chunk ID харуулах")
    ask.add_argument("--index", type=Path, default=INDEX_PATH)
    chat = sub.add_parser("chat", help="терминалын интерактив асуулт-хариулт")
    chat.add_argument("--verbose", action="store_true")
    chat.add_argument("--index", type=Path, default=INDEX_PATH)
    return parser


def _ask(connection: sqlite3.Connection, settings: Settings, question: str, verbose: bool) -> None:
    answer, route = answer_question(connection, settings, question, verbose=verbose)
    print(f"[{route.kind.upper()}] {route.reason}\n")
    print(answer)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = Settings.load()
        if args.command == "ingest":
            outcomes = ingest_all(args.index, settings, limit=args.limit)
            print(f"Локал индекс: {args.index}")
            for name, (count, refreshed) in outcomes.items():
                state = "шинэчилсэн" if refreshed else "өөрчлөлтгүй"
                print(f"- {name}: {count} мөр/хэсэг ({state})")
            print("Гүйлгээний тоон асуулт SQL template-ээр ажиллана; LLM-д SQL үүсгүүлэхгүй.")
            return 0
        if not args.index.is_file():
            raise FileNotFoundError(f"Индекс олдсонгүй: {args.index}. Эхлээд `python -m budget_rag ingest` ажиллуулна уу.")
        connection = connect(args.index)
        try:
            if args.command == "ask":
                _ask(connection, settings, args.question, args.verbose)
                return 0
            print("Төсвийн мэдээлэл хайх горим. Гарахдаа exit эсвэл quit бичнэ үү.")
            while True:
                try:
                    question = input("\nАсуулт> ").strip()
                except EOFError:
                    print()
                    break
                except KeyboardInterrupt:
                    print()
                    break
                if question.casefold() in {"exit", "quit", "гарах"}:
                    break
                if question:
                    _ask(connection, settings, question, args.verbose)
            return 0
        finally:
            connection.close()
    except (FileNotFoundError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"Алдаа: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
