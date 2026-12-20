"""The judge's prompt: the system rubric and the evidence, as text."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .evidence import Evidence, PoolItem

SYSTEM = (Path(__file__).parent.parent / "prompts" / "judge.md").read_text()


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def label_line(item: PoolItem, sim: Optional[float] = None) -> str:
    f = item.facts
    where = "library" if item.offered_at is None else f"offered {_day(item.offered_at)}"
    sim_txt = f" [sim {sim:.2f}]" if sim is not None else ""
    return (
        f"- {f['title']} ({f['year'] or '?'}) · {', '.join(f['genres'])} · "
        f"{where}{sim_txt}: {f['overview'][:170]}"
    )


def facts_block(item_type: str, release: str, f: Dict[str, Any]) -> str:
    title_line = f"Title: {f['title']}"
    if f["original_title"]:
        title_line += f" (original: {f['original_title']})"
    lines = [
        title_line,
        f"Type: {'movie' if item_type == 'mv' else 'TV series'}",
        f"Release name it arrived as: {release}",
        f"Date: {f['date'] or 'unknown'}",
        f"Genres: {', '.join(f['genres']) or 'none listed'}",
        f"Original language: {f['original_language'] or 'unknown'}",
        f"Countries: {', '.join(f['countries']) or 'unknown'}",
        f"Companies: {', '.join(f['companies']) or 'unknown'}",
    ]
    if item_type == "mv":
        lines += [
            f"Franchise: {(f['collection'] or {}).get('name') or 'none'}",
            f"Runtime: {f['runtime'] or 'unknown'} min",
            f"Director: {', '.join(f['directors']) or 'unknown'}",
        ]
    else:
        lines += [
            f"Networks: {', '.join(f['networks']) or 'unknown'}",
            f"Created by: {', '.join(f['created_by']) or 'unknown'}",
            f"Series type: {f['series_type'] or 'unknown'}",
        ]
    lines += [
        f"Cast: {', '.join(f['cast']) or 'unknown'}",
        f"Overview: {f['overview'] or 'none'}",
    ]
    return "\n".join(lines)


def people_block(people: Dict[str, List[PoolItem]]) -> str:
    """Each person's record over titles they were offered; owned library titles
    are background, since the library holds only adds and would make every
    record perfect. Skips from before ``SINCE`` are left out: the shown flag
    wasn't reliable then, so they aren't known offers."""
    lines = []
    for name, items in people.items():
        offered = [it for it in items if it.is_offer]
        owned = [it for it in items if it.added and not it.is_offer]
        if not offered and not owned:
            continue
        added = [it.facts["title"] for it in offered if it.added]
        skipped = [it.facts["title"] for it in offered if not it.added]
        if offered:
            part = f"- {name}: offered {len(offered)}, added {len(added)}"
            if added:
                part += f" ({'; '.join(added[:4])})"
            part += f", skipped {len(skipped)}"
            if skipped:
                part += f" ({'; '.join(skipped[:4])})"
        else:
            part = f"- {name}: never offered"
        if owned:
            titles = "; ".join(it.facts["title"] for it in owned[:3])
            part += f"; owns {len(owned)} older titles ({titles})"
        lines.append(part)
    return (
        "\n".join(lines)
        or "- none of these people appear in anything they added or skipped"
    )


def franchise_block(item_type: str, f: Dict[str, Any], entries: List[PoolItem]) -> str:
    collection = f.get("collection")
    if item_type != "mv" or not collection:
        return "- not part of a franchise collection"
    if not entries:
        return f"- {collection['name']}: they have no other entries"
    return "\n".join(
        f"- {it.facts['title']} ({it.facts['year']}): {'added' if it.added else 'skipped'}"
        for it in entries
    )


def buzz_block(b: Dict[str, Any]) -> str:
    lines = []
    s = b["search"]
    if not s["results"]:
        lines.append("Web search: no coverage in the last two years")
    else:
        lines.append(f"Web coverage ({len(s['results'])}):")
        lines += [
            f"- {r['date'] or 'undated'} {r['host']}: {r['title']}"
            for r in s["results"]
        ]
    lines.append(f"Ratings: {'; '.join(b['ratings']) or 'none yet'}")
    w = b["wikipedia"]
    if "lead" in w:
        lines.append(f"Wikipedia ({w['article']}): {w['lead'][:600]}")
        if w["reception"]:
            lines.append(
                f"Wikipedia reception/release section: {w['reception'][:1200]}"
            )
    else:
        lines.append(
            f"Wikipedia: {w.get('note') or 'failed (' + str(w.get('error')) + ')'}"
        )
    for a in b["articles"]:
        if "excerpt" in a:
            lines.append(f"Article {a['url']}: {a['excerpt'][:900]}")
        else:
            lines.append(f"Article {a['url']}: failed ({a['error']})")
    return "\n".join(lines)


def base_rate_line(item_type: str, rate: Tuple[int, int]) -> str:
    added, offered = rate
    kind = "movies" if item_type == "mv" else "TV series"
    if not offered:
        return f"No {kind} have been offered to them yet."
    return (
        f"Of the {offered} {kind} offered to them before today, "
        f"they added {added} ({added / offered:.0%})."
    )


def system_prompt(today: Optional[date] = None) -> str:
    return SYSTEM.format(today=(today or date.today()).isoformat())


def build_prompt(
    item_type: str,
    release: str,
    facts: Dict[str, Any],
    ev: Evidence,
    buzz: Dict[str, Any],
    today: Optional[date] = None,
) -> Tuple[str, str]:
    added = "\n".join(label_line(it, s) for it, s in ev.added) or "- none"
    skipped = "\n".join(label_line(it, s) for it, s in ev.skipped) or "- none yet"
    user = (
        f"BASE RATE\n{base_rate_line(item_type, ev.base_rate)}\n\n"
        f"ITEM\n{facts_block(item_type, release, facts)}\n\n"
        f"MOST SIMILAR TITLES THEY ADDED\n{added}\n\n"
        f"MOST SIMILAR TITLES THEY SKIPPED WHEN OFFERED\n{skipped}\n\n"
        f"THEIR HISTORY WITH THESE PEOPLE\n{people_block(ev.people)}\n\n"
        f"FRANCHISE\n{franchise_block(item_type, facts, ev.franchise)}\n\n"
        f"BUZZ AS OF TODAY\n{buzz_block(buzz)}"
    )
    return system_prompt(today), user
