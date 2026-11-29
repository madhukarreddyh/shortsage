"""Prompt-to-clip: find moments in a video from plain words.

Keyword search over the saved transcript segments, with a rerank.
Deterministic, free, server-side — no AI call, no new provider,
no embeddings (none exist in this codebase).

How it works:
1. The prompt is tokenized (Unicode words, case-folded) and a
   small English stopword list is dropped, so "the part where he
   talks about money" searches for "money". A prompt with no
   usable word left gets an honest message, never a guessed search.
2. Every transcript segment is scored by matched query terms:
   distinct terms matter most, repeated hits and terms close
   together score extra, an exact phrase match scores extra.
   A keyword also matches a longer word that starts with it
   ("invest" matches "investing") when the keyword is at least
   4 letters long.
3. Matches close together (within ~10 s) are merged into one
   moment; the window starts on a segment boundary and extends
   forward for the payoff, aiming for ~30 s and capped at the
   project's max clip length. The shared ``validate_highlights``
   validator is the final safety net (3 s minimum, clamps to the
   max, dedups >50% overlap).
4. The top 5 moments come back with start/end, a title from the
   speaker's own words, a reason built ONLY from the actual
   matched words, and the matched snippet. A prompt with no
   match returns an empty list and says so honestly — never an
   unrelated clip, never an invented moment.

Language: the transcript is searched as-is, in whatever language
it is in. A non-English prompt works the same way (Unicode
tokenization, no English-only assumptions); a prompt in another
language than the transcript simply finds nothing.
"""
import unicodedata
from collections import Counter

MAX_PROMPT_CHARS = 200
MAX_RESULTS = 5
# Matches this close together belong to one moment.
MERGE_GAP_SEC = 10.0
# Moments aim for about this long (then stop at a segment boundary).
TARGET_WINDOW_SEC = 30.0
MIN_WINDOW_SEC = 3.0

# Generic words that carry no topic ("the part where he talks
# about money" -> "money"). Only English — other languages keep
# all their words, since their stopwords are not known here.
_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "at",
    "for", "with", "from", "by", "about", "where", "when", "what",
    "which", "who", "how", "is", "are", "was", "were", "be", "been",
    "he", "she", "they", "it", "we", "you", "i", "his", "her",
    "their", "its", "this", "that", "these", "those", "there",
    "here", "talk", "talks", "talking", "talk about", "say", "says",
    "said", "part", "moment", "clip", "clips", "video", "find",
    "show", "me", "please", "just", "like", "get", "gets", "one",
})

def _clean_token(token: str) -> str:
    """Strip punctuation (Unicode category P) from both ends of a
    whitespace-delimited word. Only punctuation is stripped — never
    letters or combining marks — so Indic words stay whole: "డబ్బు"
    keeps its virama and vowel sign, which ``\\w`` would split."""
    start = 0
    end = len(token)
    while start < end and unicodedata.category(token[start]).startswith("P"):
        start += 1
    while end > start and unicodedata.category(token[end - 1]).startswith("P"):
        end -= 1
    return token[start:end]


def _words(text: str) -> list[str]:
    """Word tokens, case-folded. Whitespace-delimited (not ``\\w``):
    ``\\w`` splits Indic words at combining marks, so "డబ్బు"
    would come back as fragments."""
    return [clean for tok in (text or "").split()
            if (clean := _clean_token(tok).casefold())]


def tokenize_query(prompt: str) -> list[str]:
    """The searchable words in a prompt, in order, deduplicated.
    Empty when the prompt has no usable word left."""
    seen: list[str] = []
    for word in _words(prompt):
        if word in _STOPWORDS or word in seen:
            continue
        seen.append(word)
    return seen


def _term_hits(segment_text: str, keywords: list[str]) -> dict[str, int]:
    """How many times each keyword occurs in one segment's text.
    Exact token match, plus a longer word starting with the keyword
    (keyword at least 4 letters, so "car" never matches "careful")."""
    counts = Counter(_words(segment_text))
    hits: dict[str, int] = {}
    for keyword in keywords:
        total = counts.get(keyword, 0)
        if len(keyword) >= 4:
            for token, count in counts.items():
                if token != keyword and token.startswith(keyword):
                    total += count
        if total:
            hits[keyword] = total
    return hits


def _fmt_count(keyword: str, count: int) -> str:
    if count == 1:
        return f"'{keyword}' once"
    return f"'{keyword}' {count} times"


def search_moments(segments: list[dict], duration_sec: float,
                   prompt: str, max_clip_sec: float = 60,
                   limit: int = MAX_RESULTS) -> dict:
    """Search a transcript for a plain-words prompt.

    Returns {"keywords", "matches", "message"} where each match is
    highlight-shaped: start, end, title, reason, snippet,
    matched_terms, score. Pure function — no network, no state.
    """
    prompt = (prompt or "").strip()
    if not segments:
        return {"keywords": [], "matches": [],
                "message": "No speech was found in this video, so there is nothing to search."}
    keywords = tokenize_query(prompt)
    if not keywords:
        return {"keywords": [], "matches": [],
                "message": "Try words from what is actually said in the video — for example a name, a place, or a topic word."}
    try:
        duration = float(duration_sec or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        duration = max((float(s.get("end") or 0) for s in segments), default=0.0)
    try:
        max_len = float(max_clip_sec or 60)
    except (TypeError, ValueError):
        max_len = 60.0
    if max_len <= 0:
        max_len = 60.0
    phrase = " ".join(keywords)

    # 1. Score every segment.
    scored: list[dict] = []
    for idx, seg in enumerate(segments):
        try:
            start = float(seg.get("start") or 0)
            end = float(seg.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if end <= start or start >= duration:
            continue
        text = str(seg.get("text") or "")
        hits = _term_hits(text, keywords)
        if not hits:
            continue
        score = 10 * len(hits) + 2 * sum(hits.values())
        if phrase and phrase in text.casefold():
            score += 3
        scored.append({"idx": idx, "start": start, "end": min(end, duration),
                       "text": text, "hits": hits, "score": score})
    if not scored:
        return {"keywords": keywords, "matches": [],
                "message": f"No moment matched '{prompt}' in this video."}

    # 2. Merge matches close together into moments.
    groups: list[list[dict]] = [[scored[0]]]
    for anchor in scored[1:]:
        prev = groups[-1][-1]
        if anchor["start"] - prev["end"] <= MERGE_GAP_SEC:
            groups[-1].append(anchor)
        else:
            groups.append([anchor])

    # 3. Build a window per moment: start on the first match's
    # segment boundary, extend forward for the payoff (aim ~30 s),
    # capped at the max clip length, ending on a segment boundary.
    seg_bounds = [(float(s.get("start") or 0), float(s.get("end") or 0),
                   str(s.get("text") or "")) for s in segments
                  if _is_segment(s)]
    matches: list[dict] = []
    for group in groups:
        win_start = group[0]["start"]
        win_end = group[-1]["end"]
        target_end = min(win_start + TARGET_WINDOW_SEC, win_start + max_len, duration)
        # Extend forward through whole segments until the target.
        for b_start, b_end, _ in seg_bounds:
            if b_start < win_end:
                continue
            if b_start >= target_end:
                break
            win_end = min(b_end, win_start + max_len, duration)
            if win_end - win_start >= TARGET_WINDOW_SEC:
                break
        if win_end - win_start < MIN_WINDOW_SEC:
            continue
        # Never end past the max clip length (snap back to the last
        # segment boundary inside the cap).
        if win_end - win_start > max_len:
            capped = win_start + max_len
            inside = [b_end for b_start, b_end, _ in seg_bounds
                      if b_end <= capped and b_end > win_start]
            win_end = max(inside) if inside else capped
            if win_end - win_start < MIN_WINDOW_SEC:
                continue
        window_hits: dict[str, int] = {}
        window_text: list[str] = []
        for b_start, b_end, b_text in seg_bounds:
            if b_end <= win_start or b_start >= win_end:
                continue
            window_text.append(b_text)
            for keyword, count in _term_hits(b_text, keywords).items():
                window_hits[keyword] = window_hits.get(keyword, 0) + count
        matched_terms = sorted(window_hits)
        if not matched_terms:
            continue
        score = sum(a["score"] for a in group)
        if len(matched_terms) >= 2:
            score += 2
        if phrase and phrase in " ".join(window_text).casefold():
            score += 3
        anchor_text = (group[0]["text"] or "").strip()
        title = anchor_text[:60]
        if len(anchor_text) > 60:
            title = title.rsplit(" ", 1)[0] + "…"
        if not title:
            title = f"Moment about {keywords[0]}"
        asked = ", ".join(f"'{k}'" for k in keywords)
        heard = " and ".join(_fmt_count(k, window_hits[k]) for k in matched_terms)
        snippet = " ".join(window_text).strip()
        if len(snippet) > 200:
            snippet = snippet[:200].rsplit(" ", 1)[0] + "…"
        matches.append({
            "start": round(win_start, 2),
            "end": round(win_end, 2),
            "title": title,
            "reason": f"You asked for {asked}. The speaker says {heard} in this moment.",
            "snippet": snippet,
            "matched_terms": matched_terms,
            "score": score,
        })

    # 4. Rerank: best score first, then earliest. Drop windows that
    # overlap more than half of the shorter one (keep the best).
    matches.sort(key=lambda m: (-m["score"], m["start"]))
    kept: list[dict] = []
    for cand in matches:
        overlap = False
        for k in kept:
            shared = max(0.0, min(cand["end"], k["end"]) - max(cand["start"], k["start"]))
            shorter = min(cand["end"] - cand["start"], k["end"] - k["start"])
            if shorter > 0 and shared / shorter > 0.5:
                overlap = True
                break
        if not overlap:
            kept.append(cand)
        if len(kept) >= max(1, int(limit or MAX_RESULTS)):
            break
    if not kept:
        return {"keywords": keywords, "matches": [],
                "message": f"No moment matched '{prompt}' in this video."}
    return {"keywords": keywords, "matches": kept, "message": ""}


def _is_segment(seg: dict) -> bool:
    try:
        start = float(seg.get("start") or 0)
        end = float(seg.get("end") or 0)
    except (TypeError, ValueError):
        return False
    return end > start
