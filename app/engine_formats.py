"""File types the app reads. On its own so that light worker processes needn't load the film engine."""

RAW_EXT = {".3fr", ".arw", ".cr2", ".cr3", ".crw", ".dcr", ".dng", ".erf", ".iiq", ".k25", ".kdc",
           ".mef", ".mos", ".mrw", ".nef", ".nrw", ".orf", ".pef", ".raf", ".raw", ".rw2", ".rwl",
           ".sr2", ".srf", ".srw", ".x3f"}
HEIF_EXT = {".heic", ".heif", ".hif"}
IMG_EXT = {".tif", ".tiff", ".exr", ".png", ".jpg", ".jpeg"} | HEIF_EXT
ALL_EXT = RAW_EXT | IMG_EXT
