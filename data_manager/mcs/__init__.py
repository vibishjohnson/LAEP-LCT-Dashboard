"""
MCS installation sources: multi-file upload, immutable registration, expanding history and draft candidates.

Record-level counterpart of data_manager.ingestion (which handles the wide DfT quarterly tables). Reuses its
streaming readers and archive-safety checks; writes only inside its own workspace (LCT_MCS_WORKSPACE, default
<repo>/lct_sources). Nothing here publishes to the dashboard.
"""
