import re

PAUSE_RE = re.compile(r"\[PAUSE\s*:\s*(\d+(?:\.\d+)?)\s*\]", re.IGNORECASE)

def parse_pause_markers(text):
    """
    Returns ordered speech/pause segments.
    Example:
      [('speech', 'Halo.'), ('pause', 0.5), ('speech', 'Lanjut.')]
    """
    result = []
    pos = 0

    for m in PAUSE_RE.finditer(text):
        speech = text[pos:m.start()].strip()
        if speech:
            result.append(("speech", speech))
        result.append(("pause", float(m.group(1))))
        pos = m.end()

    tail = text[pos:].strip()
    if tail:
        result.append(("speech", tail))

    if not result and text.strip():
        result.append(("speech", text.strip()))

    return result
