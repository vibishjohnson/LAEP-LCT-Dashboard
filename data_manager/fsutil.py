"""Small shared filesystem helpers."""
import os
import time


def os_replace(src, dst, attempts=12, delay=0.05):
    """os.replace with a short retry (same pattern as promotion._os_replace / ingestion.registry._replace_retry): on Windows
    a scanner/indexer briefly holding a just-written file makes the rename fail with PermissionError. A persistent failure
    is re-raised after the retries."""
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))
