import json
import os

from .main import index_document


def seed_documents(db, path=None):
    path = path or os.path.join(os.path.dirname(__file__), "..", "data", "seed_documents.json")
    docs = json.load(open(path))
    count = 0
    for d in docs:
        from .models import Document
        if db.query(Document).filter_by(title=d["title"]).one_or_none():
            continue
        index_document(db, d["title"], d["text"], owner_id="public", visibility="public",
                       source_ref=d.get("source_ref", ""))
        count += 1
    return count
