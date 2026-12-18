#!/usr/bin/env python3
"""ScreenLog サマリー生成モジュール

このモジュールはOCRログを整形して出力します。
実際の「何をしていたか」のサマライズはLLMが行う前提です。
"""

import argparse
from datetime import datetime, timedelta
from collections import Counter, defaultdict
from pathlib import Path
from .logger import read_log_entries, LogEntry
from .project_rules import SummaryRules, keyword_matches, load_summary_rules

QUALITY_RISK_APPS = {"tldv", "loginwindow", "unknown"}

# 非帰属（どのプロジェクトにもマッチしない）分数がこの割合以上のとき、
# 日次レビューの「怪しい判定・改善メモ」に辞書更新の検討を促す。
UNATTRIBUTED_FLAG_RATIO = 0.3

# 放置(idle)fallback heuristic: idleフラグの無い旧ログ向けに、
# OCR先頭60字がほぼ変化しないまま続く区間を放置とみなすための閾値。
IDLE_FALLBACK_PREFIX_LENGTH = 60
IDLE_FALLBACK_MAX_DISTINCT_PREFIXES = 2
IDLE_FALLBACK_MIN_STREAK = 10
IDLE_FALLBACK_MIN_MINUTES = 30


def entry_app_name(entry: LogEntry | dict) -> str:
    """v2ログではworking_app、旧ログではactive_appを作業アプリ名として使う。"""
    return str(entry.get("working_app") or entry.get("active_app") or "Unknown")


def entry_window_title(entry: LogEntry | dict) -> str:
    """v2ログではworking_title、旧ログではwindow_titleを使う。"""
    return str(entry.get("working_title") or entry.get("window_title") or "")


def entry_duration(entry: LogEntry | dict) -> int:
    """ログエントリの継続時間を分単位で取得する。"""
    try:
        return max(1, int(entry.get("duration_minutes") or 1))
    except (TypeError, ValueError):
        return 1


def _entry_haystack(entry: LogEntry | dict) -> str:
    return "\n".join(
        str(entry.get(key) or "")
        for key in (
            "working_app",
            "working_title",
            "active_app",
            "window_title",
            "focused_app",
            "focused_title",
            "ocr_text",
        )
    )


def extract_topic_hints(
    entries: list[LogEntry] | list[dict],
    *,
    rules: SummaryRules | None = None,
) -> list[str]:
    """OCR本文から日次振り返りに使いやすいトピック候補を抽出する。"""
    if rules is None:
        rules = load_summary_rules()
    haystack = "\n".join(
        "\n".join(
            str(entry.get(key) or "")
            for key in ("working_title", "window_title", "ocr_text")
        )
        for entry in entries
    )
    lower_haystack = haystack.casefold()
    hints = []
    for keyword in rules.topic_keywords:
        if keyword.casefold() in lower_haystack:
            hints.append(keyword)
    return hints


def infer_project_hints(
    entries: list[LogEntry] | list[dict],
    *,
    rules: SummaryRules | None = None,
) -> dict[str, int]:
    """ログ本文・タイトルから、関係しそうなプロジェクト候補を数える。"""
    if rules is None:
        rules = load_summary_rules()
    counts: dict[str, int] = {}
    for entry in entries:
        haystack = _entry_haystack(entry).casefold()
        for project, keywords in rules.project_keywords.items():
            if any(keyword_matches(keyword, haystack) for keyword in keywords):
                counts[project] = counts.get(project, 0) + entry_duration(entry)
    return dict(sorted(counts.items(), key=lambda item: item[1], reverse=True))


def _entry_matches_any_project(entry: LogEntry | dict, rules: SummaryRules) -> bool:
    """エントリがrules.project_keywordsのいずれかにマッチするか判定する。"""
    haystack = _entry_haystack(entry).casefold()
    return any(
        keyword_matches(keyword, haystack)
        for keywords in rules.project_keywords.values()
        for keyword in keywords
    )


def unattributed_app_minutes(
    entries: list[LogEntry] | list[dict],
    *,
    rules: SummaryRules | None = None,
) -> dict[str, int]:
    """どのプロジェクトにもマッチしなかったエントリの分数をworking_app別に集計する。"""
    if rules is None:
        rules = load_summary_rules()
    unattributed: dict[str, int] = {}
    for entry in entries:
        if _entry_matches_any_project(entry, rules):
            continue
        app = entry_app_name(entry)
        unattributed[app] = unattributed.get(app, 0) + entry_duration(entry)
    return dict(sorted(unattributed.items(), key=lambda item: item[1], reverse=True))


def _ocr_prefix(entry: LogEntry | dict) -> str:
    """fallback heuristic比較用に、OCR本文先頭60字（strip後）を返す。"""
    return str(entry.get("ocr_text") or "").strip()[:IDLE_FALLBACK_PREFIX_LENGTH]


def _detect_fallback_idle_indices(entries: list[LogEntry] | list[dict]) -> set[int]:
    """idleフラグの無い旧ログ向けに、放置と推定できる連続ブロックのindexを返す。

    連続するエントリ列で、異なるOCR先頭60字（strip後）が2種類以下のまま
    10件以上・合計30分以上続く極大ブロックを放置と推定する。既にidle:trueの
    エントリはここでは対象にしない（呼び出し側で別集計するため）。

    貪欲な拡張だけだと、静的ブロックに隣接する単発のアクティブエントリ
    （そのprefixがブロック内に1回しか出現しない）まで吸収してしまうため、
    ブロック確定後に先頭/末尾の「1回しか出現しないprefix」のエントリを外し、
    件数・分数の閾値を再判定する。1回きりのprefixは切り替わり際のアクティブ画面、
    複数回出現するprefixは静的画面のゆらぎ/フリッカーとみなす。
    """
    idle_indices: set[int] = set()
    total = len(entries)
    i = 0
    while i < total:
        if entries[i].get("idle") or entries[i].get("segment_id"):
            i += 1
            continue

        distinct_prefixes: dict[str, None] = {}
        j = i
        while j < total and not (entries[j].get("idle") or entries[j].get("segment_id")):
            prefix = _ocr_prefix(entries[j])
            if prefix not in distinct_prefixes and len(distinct_prefixes) >= IDLE_FALLBACK_MAX_DISTINCT_PREFIXES:
                break
            distinct_prefixes[prefix] = None
            j += 1

        # 先頭/末尾の単発prefixエントリをブロックから外す（隣接アクティブの誤分類防止）。
        # ブロック内のdistinct prefixは最大2種類なので、元ブロックでの出現回数で判定してよい。
        prefix_counts = Counter(_ocr_prefix(entries[k]) for k in range(i, j))
        start, end = i, j
        while start < end and prefix_counts[_ocr_prefix(entries[start])] == 1:
            start += 1
        while end > start and prefix_counts[_ocr_prefix(entries[end - 1])] == 1:
            end -= 1

        block = entries[start:end]
        block_minutes = sum(entry_duration(entry) for entry in block)
        if len(block) >= IDLE_FALLBACK_MIN_STREAK and block_minutes >= IDLE_FALLBACK_MIN_MINUTES:
            idle_indices.update(range(start, end))

        i = j if j > i else i + 1

    return idle_indices


def _idle_breakdown(
    entries: list[LogEntry] | list[dict],
) -> tuple[list[LogEntry] | list[dict], int, int]:
    """idle:trueエントリとfallback推定ブロックを分離する。

    Returns:
        (active_entries, explicit_idle_minutes, fallback_idle_minutes):
        放置分を除いたエントリ一覧、idle:trueによる放置分数、
        fallback heuristicによる放置推定分数。
    """
    fallback_indices = _detect_fallback_idle_indices(entries)
    active_entries: list[LogEntry] | list[dict] = []
    explicit_minutes = 0
    fallback_minutes = 0
    for index, entry in enumerate(entries):
        if entry.get("idle"):
            explicit_minutes += entry_duration(entry)
        elif entry.get("recording_excluded"):
            continue
        elif index in fallback_indices:
            fallback_minutes += entry_duration(entry)
        else:
            active_entries.append(entry)
    return active_entries, explicit_minutes, fallback_minutes


def split_idle_entries(
    entries: list[LogEntry] | list[dict],
) -> tuple[list[LogEntry] | list[dict], int]:
    """放置(idle)と判定したエントリを除いたリストと、放置分数の合計を返す。

    (1) entry.get("idle")がtruthyのエントリ、(2) fallback heuristicで放置と
    推定した旧ログ向けブロック、の両方を放置として除外する。
    """
    active_entries, explicit_minutes, fallback_minutes = _idle_breakdown(entries)
    return active_entries, explicit_minutes + fallback_minutes


def detect_quality_flags(
    entries: list[LogEntry] | list[dict],
    *,
    rules: SummaryRules | None = None,
) -> list[str]:
    """日次レビューで人間が確認すべきログ品質の怪しい点を抽出する。"""
    if not entries:
        return ["記録がありません。ScreenLog本体の稼働状態を確認してください。"]
    if rules is None:
        rules = load_summary_rules()

    total = len(entries)
    legacy_count = sum(
        1 for entry in entries if not entry.get("schema_version") or not entry.get("working_app")
    )
    unknown_count = sum(
        1 for entry in entries if entry_app_name(entry).strip().casefold() in QUALITY_RISK_APPS
    )
    short_ocr_count = sum(
        1 for entry in entries if len(str(entry.get("ocr_text") or "").strip()) < 50
    )
    focus_mismatch_count = sum(
        1
        for entry in entries
        if entry.get("focused_app")
        and str(entry.get("focused_app")).casefold() != entry_app_name(entry).casefold()
    )

    flags: list[str] = []
    if unknown_count:
        flags.append(
            f"Unknown/tldv/loginwindow が作業アプリ扱いの記録が {unknown_count}/{total} 件あります。"
        )
    if legacy_count:
        flags.append(
            f"legacy形式またはworking_appなしの記録が {legacy_count}/{total} 件あります。"
        )
    if short_ocr_count:
        flags.append(f"短いOCRしかない記録が {short_ocr_count}/{total} 件あります。")
    if focus_mismatch_count:
        flags.append(
            f"focused_app と working_app が異なる記録が {focus_mismatch_count}/{total} 件あります。"
        )
    if not infer_project_hints(entries, rules=rules):
        flags.append("推定プロジェクトが見つかりません。キーワード辞書かログ品質の確認が必要です。")

    total_minutes = sum(entry_duration(entry) for entry in entries)
    unattributed_minutes_by_app = unattributed_app_minutes(entries, rules=rules)
    unattributed_minutes = sum(unattributed_minutes_by_app.values())
    if total_minutes and unattributed_minutes >= total_minutes * UNATTRIBUTED_FLAG_RATIO:
        top_apps = ", ".join(
            f"{app} {minutes}分"
            for app, minutes in list(unattributed_minutes_by_app.items())[:3]
        )
        flags.append(
            f"どのプロジェクトにも帰属しない作業が{unattributed_minutes}分"
            f"（上位: {top_apps}）。summary-rules.json の辞書更新を検討"
        )

    return flags or ["大きな異常は検出されませんでした。目視で作業理解だけ確認してください。"]


def calculate_app_usage(entries: list[LogEntry]) -> dict[str, int]:
    """
    アプリ使用時間を計算

    Args:
        entries: ログエントリのリスト

    Returns:
        dict: アプリ名と使用分数のマップ
    """
    usage = defaultdict(int)

    for entry in entries:
        app = entry_app_name(entry)
        usage[app] += entry_duration(entry)

    return dict(sorted(usage.items(), key=lambda x: x[1], reverse=True))


def group_entries_by_time_block(entries: list[LogEntry], block_minutes: int = 30) -> dict:
    """
    エントリを時間ブロックでグループ化

    Args:
        entries: ログエントリのリスト
        block_minutes: ブロックの分数

    Returns:
        dict: 時間ブロックごとのエントリ
    """
    blocks = defaultdict(list)

    for entry in entries:
        ts = datetime.fromisoformat(entry["start_time"])
        block_start = ts.replace(
            minute=(ts.minute // block_minutes) * block_minutes,
            second=0,
            microsecond=0
        )
        blocks[block_start].append(entry)

    return dict(sorted(blocks.items()))


def default_daily_summary_path(date: datetime | None = None, home: Path | None = None) -> Path:
    """日次ScreenLogサマリーのデフォルト保存先を返す。"""
    if date is None:
        date = datetime.now()
    root = home if home is not None else Path.home()
    return root / "daily-notes" / "JOURNAL" / "Daily" / f"{date.strftime('%Y-%m-%d')}_screenlog-summary.md"


def _time_range(entries: list[LogEntry] | list[dict]) -> str:
    if not entries:
        return "-"
    return f"{entries[0]['start_time'][11:16]} 〜 {entries[-1]['start_time'][11:16]}"


def _trim_text(text: str, limit: int = 260) -> str:
    compact = " ".join(line.strip() for line in text.splitlines() if line.strip())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "..."


def generate_daily_review_from_entries(
    entries: list[LogEntry] | list[dict],
    date: datetime,
    max_entries_per_block: int = 2,
) -> str:
    """毎日確認するためのScreenLog日次レビューMarkdownを生成する。"""
    lines = [
        f"# {date.strftime('%Y-%m-%d')} ScreenLog Daily Summary",
        "",
        "ScreenLogの自動記録を、人間が毎日確認して改善点に気づくためのMVPサマリーです。",
        "",
    ]

    if not entries:
        lines.extend(
            [
                "## 今日の作業概況",
                "",
                "- 記録数: 0件",
                "- 記録時間: -",
                "",
                "## 怪しい判定・改善メモ",
                "",
                "- 記録がありません。ScreenLog本体の稼働状態を確認してください。",
                "",
                "## 確認メモ",
                "",
                "- [ ] 今日の作業理解は合っているか確認する",
                "- [ ] 怪しい判定を1つ以上Issue/メモ化する",
                "- [ ] business-contextへ流す価値がある内容を確認する",
            ]
        )
        return "\n".join(lines)

    rules = load_summary_rules()
    active_entries, explicit_idle_minutes, fallback_idle_minutes = _idle_breakdown(entries)
    idle_minutes = explicit_idle_minutes + fallback_idle_minutes
    # 全エントリが放置と判定された場合はactive_entriesが空になりうる。
    # その場合detect_quality_flagsが「記録がありません」を返してしまうため、
    # quality_flagsだけは元のentries全体で判定する。
    quality_entries = active_entries if active_entries else entries
    app_usage = calculate_app_usage(active_entries)  # type: ignore[arg-type]
    project_hints = infer_project_hints(active_entries, rules=rules)
    quality_flags = detect_quality_flags(quality_entries, rules=rules)
    if fallback_idle_minutes:
        quality_flags = list(quality_flags) + [
            f"放置推定 {fallback_idle_minutes}分（旧ログheuristic）"
        ]
    # 時間帯別セクションは放置ブロックも含めて表示するため、entries全体を使う。
    time_blocks = group_entries_by_time_block(entries, 30)  # type: ignore[arg-type]
    total_minutes = sum(app_usage.values())

    lines.extend(
        [
            "## 今日の作業概況",
            "",
            f"- 記録数: {len(entries)}件",
            f"- 記録時間: {_time_range(entries)}",
            f"- 推定記録分数: {total_minutes}分",
        ]
    )
    if idle_minutes:
        lines.append(f"- 放置: {idle_minutes}分")
    lines.extend(
        [
            "",
            "## 作業アプリ",
            "",
        ]
    )
    for app, minutes in list(app_usage.items())[:8]:
        pct = (minutes / total_minutes) * 100 if total_minutes else 0
        lines.append(f"- {app}: {minutes}分 ({pct:.0f}%)")

    lines.extend(["", "## 推定プロジェクト", ""])
    if project_hints:
        for project, minutes in list(project_hints.items())[:8]:
            lines.append(f"- {project}: {minutes}分相当のシグナル")
    else:
        lines.append("- 推定できませんでした。")

    lines.extend(["", "## 時間帯別", ""])
    for block_time, block_entries in time_blocks.items():
        time_str = block_time.strftime("%H:%M")
        end_time = (block_time + timedelta(minutes=30)).strftime("%H:%M")
        block_usage = calculate_app_usage(block_entries)
        main_app = next(iter(block_usage.keys()), "Unknown")
        block_projects = infer_project_hints(block_entries, rules=rules)
        project_text = ", ".join(list(block_projects.keys())[:3]) if block_projects else "未推定"
        lines.append(f"### {time_str} - {end_time} / {main_app}")
        lines.append(f"- 推定プロジェクト: {project_text}")

        output_count = 0
        for entry in block_entries:
            if output_count >= max_entries_per_block:
                break
            ocr_text = str(entry.get("ocr_text") or "").strip()
            if not ocr_text:
                continue
            ts = str(entry["start_time"])[11:16]
            window = entry_window_title(entry)[:80] or "-"
            lines.append(f"- {ts} {entry_app_name(entry)} / {window}")
            lines.append(f"  - OCR抜粋: {_trim_text(ocr_text)}")
            output_count += 1
        if output_count == 0:
            lines.append("- 有意なOCRテキストなし。")
        lines.append("")

    lines.extend(["## 怪しい判定・改善メモ", ""])
    for flag in quality_flags:
        lines.append(f"- {flag}")

    lines.extend(
        [
            "",
            "## 確認メモ",
            "",
            "- [ ] 今日の作業理解は合っているか確認する",
            "- [ ] 怪しい判定を1つ以上Issue/メモ化する",
            "- [ ] business-contextへ流す価値がある内容を確認する",
            "",
            "## 元データ",
            "",
            f"- ScreenLog raw log: ~/Library/Application Support/ScreenLog/logs/{date.strftime('%Y-%m-%d')}.jsonl",
        ]
    )
    return "\n".join(lines)


def generate_daily_review(date: datetime | None = None, max_entries_per_block: int = 2) -> str:
    """当日のログから日次レビューMarkdownを生成する。"""
    if date is None:
        date = datetime.now()
    entries = read_log_entries(date)
    return generate_daily_review_from_entries(entries, date, max_entries_per_block)


def generate_raw_log(date: datetime | None = None, max_entries_per_block: int = 2) -> str:
    """
    LLMが解釈するための整形済みログを生成

    Args:
        date: 対象日付。Noneの場合は今日
        max_entries_per_block: 時間ブロックあたりの最大エントリ数

    Returns:
        str: マークダウン形式の整形済みログ
    """
    if date is None:
        date = datetime.now()

    entries = [entry for entry in read_log_entries(date) if not entry.get("recording_excluded")]

    if not entries:
        return f"## {date.strftime('%Y-%m-%d')} のScreenLog\n\n記録がありません。"

    app_usage = calculate_app_usage(entries)
    time_blocks = group_entries_by_time_block(entries, 30)
    topic_hints = extract_topic_hints(entries)

    lines = [
        f"## {date.strftime('%Y-%m-%d')} のScreenLog",
        "",
        f"**記録数**: {len(entries)}件",
        f"**記録時間**: {entries[0]['start_time'][11:16]} 〜 {entries[-1]['start_time'][11:16]}",
        "",
        "---",
        "",
        "### 作業アプリ使用時間",
        "",
    ]

    # アプリ使用時間
    total = sum(app_usage.values())
    for app, minutes in list(app_usage.items())[:10]:
        pct = (minutes / total) * 100 if total > 0 else 0
        bar = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
        lines.append(f"- {app}: {minutes}分 ({pct:.0f}%) {bar}")

    if topic_hints:
        lines.extend(["", "### 検出トピック候補", ""])
        for hint in topic_hints:
            lines.append(f"- {hint}")

    lines.extend(["", "---", "", "### 時間帯別の作業内容（OCRテキスト）", ""])
    lines.append("以下は各時間帯のスクリーンショットからOCRで抽出したテキストです。")
    lines.append("これを読んで、ユーザーが何をしていたか、何を学んだかをサマライズしてください。")
    lines.append("")

    # 時間帯別ログ
    for block_time, block_entries in time_blocks.items():
        time_str = block_time.strftime("%H:%M")
        end_time = (block_time + timedelta(minutes=30)).strftime("%H:%M")

        # このブロックのメインアプリ
        block_usage = calculate_app_usage(block_entries)
        main_app = next(iter(block_usage.keys()), "Unknown")

        lines.append(f"### {time_str} - {end_time}（{main_app}）")
        lines.append("")

        # 重複を避けつつ、代表的なエントリのみ出力
        seen_prefixes = set()
        output_count = 0

        for entry in block_entries:
            if output_count >= max_entries_per_block:
                break

            ocr_text = entry.get("ocr_text", "").strip()
            if not ocr_text or len(ocr_text) < 50:
                continue

            # 重複チェック（最初の100文字で判定）
            prefix = ocr_text[:100]
            if prefix in seen_prefixes:
                continue
            seen_prefixes.add(prefix)

            ts = entry["start_time"][11:16]
            app = entry_app_name(entry)
            window = entry_window_title(entry)[:60]

            lines.append(f"**{ts}** [{app}] {window}")
            if entry.get("focused_app") and entry.get("focused_app") != app:
                lines.append(
                    f"- focused: {entry.get('focused_app')} / capture: {entry.get('capture_mode', '-')}"
                )
            lines.append("```")
            # OCRテキストは長すぎる場合は切り詰め
            if len(ocr_text) > 1500:
                lines.append(ocr_text[:1500] + "\n...(省略)")
            else:
                lines.append(ocr_text)
            lines.append("```")
            lines.append("")

            output_count += 1

        if output_count == 0:
            lines.append("（このブロックには有意なOCRテキストがありませんでした）")
            lines.append("")

    return "\n".join(lines)


def generate_summary(date: datetime | None = None) -> str:
    """
    日次サマリーを生成（後方互換性のため維持）

    Args:
        date: 対象日付。Noneの場合は今日

    Returns:
        str: マークダウン形式のサマリー
    """
    return generate_raw_log(date)


def main():
    """CLIエントリーポイント"""
    parser = argparse.ArgumentParser(
        description="ScreenLog - 作業ログ出力（LLMサマライズ用）"
    )
    parser.add_argument(
        "-d", "--date",
        type=str,
        default=None,
        help="対象日付（YYYY-MM-DD形式）。デフォルト: 今日"
    )
    parser.add_argument(
        "-o", "--output",
        type=str,
        default=None,
        help="出力ファイルパス。指定しない場合は標準出力"
    )
    parser.add_argument(
        "-n", "--max-per-block",
        type=int,
        default=2,
        help="時間ブロックあたりの最大エントリ数。デフォルト: 2"
    )
    parser.add_argument(
        "--daily-review",
        action="store_true",
        help="毎日確認する日次レビュー形式で出力"
    )
    parser.add_argument(
        "--daily-note",
        action="store_true",
        help="日次レビューをdaily-notes配下のデフォルトパスへ保存"
    )

    args = parser.parse_args()

    if args.date:
        date = datetime.strptime(args.date, "%Y-%m-%d")
    else:
        date = datetime.now()

    if args.daily_review or args.daily_note:
        output = generate_daily_review(date, max_entries_per_block=args.max_per_block)
    else:
        output = generate_raw_log(date, max_entries_per_block=args.max_per_block)

    output_path = args.output
    if args.daily_note and not output_path:
        output_path = str(default_daily_summary_path(date))

    if output_path:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(output)
        print(f"ログを {path} に保存しました")
    else:
        print(output)


if __name__ == "__main__":
    main()
