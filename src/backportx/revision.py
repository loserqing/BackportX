"""Bounded feedback from production-only compiler diagnostics, before independent tests."""

import re
from .model import require


class Revision:
    def __init__(self, client):
        self.client = client
        self.last = None
        self.feedback = None
        self.scope = None

    def __call__(self, request):
        if self.feedback:
            require(request == self.scope, "model scope changed on retry")
            request = {
                **request,
                "correction": dict(previous=self.last, diagnostics=self.feedback),
            }
        else:
            self.scope = request
        self.last = self.client(request)
        return self.last


def diagnostics(result):
    items = (
        [dict(code="unchanged_call_resolved_to_different_overload")]
        if result.get("overload_drift")
        else []
    )
    for row in result.get("errors", []):
        fields = row.split("\t")
        if len(fields) < 4 or not re.fullmatch(r"compiler\.err\.[\w.]+", fields[2]):
            continue
        # A symbol is useful. Raw compiler messages can contain file names or excerpts.
        symbol = re.search(
            r"symbol:\s+(?:variable|method|class)\s+([a-zA-Z_$][\w$]*)", fields[3]
        )
        item = dict(code=fields[2])
        if symbol:
            item["symbol"] = symbol[1]
        if item not in items:
            items.append(item)
    return items[:8]


def adapt(build, client, bind, record):
    if client is None or bind is None:
        return build(client)
    request = Revision(client)
    attempts = []
    for index in range(2):
        try:
            result = build(request)
        except ValueError as error:
            retry_codes = {
                "model relied on unconfirmed old API ": "unconfirmed_legacy_api",
                "model returned unchanged code ": "unchanged_method_body",
            }
            retry_codes.update(
                {
                    "model changed a legacy guard or effect": "legacy_behavior_lost",
                    "model introduced an unrelated call": "unrelated_call",
                }
            )
            reason = next(
                (
                    code
                    for key, code in retry_codes.items()
                    if str(error).startswith(key)
                ),
                None,
            )
            if index or not request.last or reason is None:
                raise
            feedback = [dict(code=reason)]
            attempts.append(dict(feedback=feedback))
        else:
            if request.last is None:
                return result
            evidence = bind("draft-" + str(index + 1), result[1])
            feedback = diagnostics(evidence)
            attempts.append(
                dict(
                    candidate=result[1].id, feedback=feedback, status=evidence["status"]
                )
            )
            if not feedback or index:
                record(attempts)
                return result
        record(attempts)
        request.feedback = feedback
    raise ValueError("unresolved adaptation")
