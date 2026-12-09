import re

SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")
WORD_RE = re.compile(r"\S+")

def word_count(text):
    return len(WORD_RE.findall(text))

def smart_split(text, max_words=120):
    """
    Split by sentence boundaries first, then paragraphs.
    Never intentionally cuts in the middle of a sentence unless a single
    sentence itself exceeds max_words.
    """
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
    parts = []
    current = []

    for paragraph in paragraphs:
        sentences = [s.strip() for s in SENTENCE_RE.split(paragraph) if s.strip()]
        if not sentences:
            continue

        for sentence in sentences:
            candidate = (" ".join(current + [sentence])).strip()
            if current and word_count(candidate) > max_words:
                parts.append(" ".join(current).strip())
                current = [sentence]
            else:
                current.append(sentence)

        if current:
            parts.append(" ".join(current).strip())
            current = []

    return [p for p in parts if p]
