"""Print only selected source-audio fields, never stream URLs or credentials."""

SOUNDCLOUD_QUALITY_TEMPLATE = (
    "before_dl:APP_AUDIO\t%(.{extractor_key,title,acodec,abr,asr,format_id,format_note,ext})j"
)
