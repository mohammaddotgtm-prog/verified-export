"""Exact response bytes -> the text a browser shows, plus a byte-level record of every replacement character.

Servers can label a response UTF-8 and still send bytes that are not UTF-8 (for example a lone 0xAE, a Latin-1 "®",
inside one free-text value). A browser turns each invalid sequence into U+FFFD. This module does the same (Python's UTF-8
decoder with errors="replace" follows the same one-replacement-per-maximal-subpart rule), and records where each
replacement came from: an invalid byte sequence, or a literal EF BF BD the server really sent."""
import codecs

SENT0 = 0xF0000          # private-use plane 15: one marker character per replacement, to find which cell it landed in
SENT_MAX = 0xFFFFD - SENT0
LIT = "�"


def decode(raw: bytes):
    """-> (text, issues). text: exactly what a browser's UTF-8 decoder gives (leading BOM dropped).
    issues: [{"kind": "invalid" | "literal_fffd", "offset": byte offset, "hex": "ae"}] in byte order."""
    text, issues, _ = _walk(raw, marked=False)
    return text, issues


def marked_text(raw: bytes):
    """-> text where the k-th replacement (invalid sequence or literal U+FFFD) is the marker chr(SENT0 + k) instead of
    U+FFFD, or None if markers cannot be used (too many replacements, or the page already contains such characters)."""
    text, issues, ok = _walk(raw, marked=True)
    return text if ok else None


def _walk(raw, marked):
    mv, pos, n = memoryview(raw), 0, len(raw)
    pieces, issues, ok = [], [], True

    def valid(chunk, base):
        nonlocal ok
        if marked and any(ord(c) >= SENT0 for c in chunk):     # the page itself uses marker characters: can't map
            ok = False
        if LIT in chunk:                                  # literal EF BF BD sent by the server
            out, i = [], 0
            while (j := chunk.find(LIT, i)) != -1:
                out.append(chunk[i:j])
                off = base + len(chunk[:j].encode("utf-8"))
                issues.append({"kind": "literal_fffd", "offset": off, "hex": "ef bf bd"})
                out.append(_mark(len(issues) - 1) if marked else LIT)
                i = j + 1
            out.append(chunk[i:])
            chunk = "".join(out)
        pieces.append(chunk)

    def _mark(k):
        nonlocal ok
        if k > SENT_MAX:
            ok = False
            return LIT
        return chr(SENT0 + k)

    while pos < n:
        try:
            s, _ = codecs.utf_8_decode(mv[pos:], "strict", True)
            valid(s, pos)
            break
        except UnicodeDecodeError as e:
            s, _ = codecs.utf_8_decode(mv[pos:pos + e.start], "strict", True)
            valid(s, pos)
            issues.append({"kind": "invalid", "offset": pos + e.start, "hex": bytes(mv[pos + e.start:pos + e.end]).hex(" ")})
            pieces.append(_mark(len(issues) - 1) if marked else LIT)
            pos += e.end
    text = "".join(pieces)
    if text.startswith("\ufeff"):                          # the browser's decoder drops a leading BOM
        text = text[1:]
    return text, issues, ok


def issue_index(ch):
    """Marker character -> index into the issues list, or None."""
    k = ord(ch) - SENT0
    return k if 0 <= k <= SENT_MAX else None
