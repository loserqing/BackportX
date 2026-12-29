"""Project locally anchored Java edits onto branches that predate some upstream guards."""

from difflib import SequenceMatcher
from .model import COMMENT, name, tokens, txt, walk
from .semantics import params


def sig(n):
    return tuple(tokens(n))


def children(block):
    return [x for x in block.named_children if x.type not in COMMENT]


def guard(n):
    if n.type != "if_statement" or n.child_by_field_name("alternative"):
        return False
    body = n.child_by_field_name("consequence")
    statements = children(body) if body.type == "block" else [body]
    return len(statements) == 1 and statements[0].type in {
        "throw_statement",
        "return_statement",
    }


def local_names(nodes):
    return {name(x) for n in nodes for x in walk(n) if x.type == "variable_declarator"}


def small_delta(before, after, target):
    """Only project aligned replacements or insertions with unique unchanged context.

    Old-only statements are never deleted. A base statement moved by upstream but
    already absent from the target is not imported as a new requirement.
    """
    if not params(before) == params(after) == params(target):
        return None
    aa, bb, tt = [children(m.body) for m in (before, after, target)]
    if not aa or not tt or max(map(len, (aa, bb, tt))) > 160:
        return None
    a, b, t = [[sig(n) for n in nodes] for nodes in (aa, bb, tt)]

    def ops(x, y):
        return SequenceMatcher(None, x, y, autojunk=False).get_opcodes()

    position = {}
    absent = set()
    for op, i, j, left, r in ops(a, t):
        if op == "equal":
            position.update(zip(range(i, j), range(left, r)))
        elif op == "delete":
            absent.update(range(i, j))
    # Remove absent, unchanged guards from the incoming alignment first.
    # Otherwise a moved guard can win a tie against the actual insertion anchor.
    moved = {
        a[k]
        for k in absent
        if guard(aa[k]) and a.count(a[k]) == 1 and a[k] not in t and b.count(a[k]) == 1
    }
    if moved:
        bb = [n for n in bb if sig(n) not in moved]
        b = [sig(n) for n in bb]
    edits = []
    base_locals = local_names(aa)
    count = 0
    for op, i, j, left, r in ops(a, b):
        if op == "equal":
            continue
        if op == "delete":
            if any(
                k not in absent or a[k] in t or not guard(aa[k]) for k in range(i, j)
            ):
                return None
            continue
        incoming = bb[left:r]
        if any(s in a or s in t or b.count(s) != 1 for s in b[left:r]):
            return None
        if not incoming or len(incoming) > 5 or not guard(incoming[-1]):
            return None
        if any(
            n.type != "local_variable_declaration" and not guard(n) for n in incoming
        ):
            return None
        matches = [position[k] for k in range(i, j) if k in position]
        if op == "replace":
            if not matches or matches != list(range(matches[0], matches[-1] + 1)):
                return None
            if not all(
                guard(aa[k])
                and a.count(a[k]) == 1
                and (
                    (k in position and t.count(a[k]) == 1)
                    or (k in absent and a[k] not in t)
                )
                for k in range(i, j)
            ):
                return None
            start, end = matches[0], matches[-1] + 1
            # Adjacent context must identify the right edge of a partial replacement.
            if (
                j == len(a)
                or position.get(j) != end
                or t.count(a[j]) != 1
                or a.count(a[j]) != 1
            ):
                return None
        else:
            if (
                i == 0
                or i - 1 not in position
                or a.count(a[i - 1]) != 1
                or t.count(a[i - 1]) != 1
            ):
                return None
            start = end = position[i - 1] + 1
            if i < len(a):
                if start >= len(t):
                    return None
                if position.get(i) != start:
                    # A later loop body may have drifted. Its header must still match.
                    h, k = aa[i], tt[start]
                    if h.type != k.type or h.type not in (
                        "for_statement",
                        "enhanced_for_statement",
                        "while_statement",
                    ):
                        return None

                    def header(n):
                        return tuple(
                            tok
                            for part in n.children
                            if part != n.child_by_field_name("body")
                            for tok in tokens(part)
                        )

                    if header(h) != header(k):
                        return None
            elif start != len(t):
                return None
        if start >= len(tt):
            return None
        # Do not import a local binding across a changed declaration or hide an old name.
        introduced = local_names(incoming)
        if introduced & (set(tokens(target.body)) | set(params(target))):
            return None
        identifiers = {
            txt(x) for n in incoming for x in walk(n) if x.type == "identifier"
        }
        if identifiers & (local_names(tt) - base_locals):
            return None
        for dep in identifiers & base_locals:
            anchors = [k for k, n in enumerate(aa[:i]) if dep in local_names([n])]
            if len(anchors) != 1 or position.get(anchors[0], start) >= start:
                return None
        lo = tt[start].start_byte
        hi = tt[end - 1].end_byte if end > start else lo
        if any(
            n.type in COMMENT and lo <= n.start_byte < hi for n in walk(target.body)
        ):
            return None
        prefix = target.body.text[: lo - target.body.start_byte].split(b"\n")[-1]
        sep = b"\n" + prefix if not prefix.strip() else b" "
        text = sep.join(x.text for x in incoming) + (sep if start == end else b"")
        edits.append((lo - target.body.start_byte, hi - target.body.start_byte, text))
        count += len(incoming)
    if not edits or count > 8:
        return None
    raw = target.body.text
    limit = len(raw)
    for lo, hi, text in reversed(edits):
        if hi >= limit:
            return None
        raw = raw[:lo] + text + raw[hi:]
        limit = lo
    return raw.decode()
