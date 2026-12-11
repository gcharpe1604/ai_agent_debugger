"""The policy search tool: keyword match over three short documents."""

import re

POLICIES = [
    {
        "title": "Returns and refunds",
        "text": "Items can be returned within 14 days of delivery, unused and in the original "
        "packaging. Refunds reach the original payment method within 5 working days of the "
        "return arriving.",
    },
    {
        "title": "Shipping times",
        "text": "Orders ship within 2 working days. Standard delivery takes 3 to 5 working days "
        "after shipping. Every shipped order has a tracking number from the carrier.",
    },
    {
        "title": "Cancellations",
        "text": "An order can be cancelled free of charge until it ships. After that, it can be "
        "returned once it has been delivered.",
    },
]


def _words(text):
    # The first five letters, so that "returned" and "returns" match.
    return {word[:5] for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) > 3}


def search_policy(query):
    wanted = _words(query)
    scored = [(len(wanted & _words(f"{doc['title']} {doc['text']}")), doc) for doc in POLICIES]
    best = sorted((item for item in scored if item[0]), key=lambda item: -item[0])
    return {"results": [doc for _, doc in best[:2]]}
