"""Read file sizes with one directory enumeration per archive folder."""

import os
import stat


def archive_files(root, first_part=""):
    """Yield top-level path names and sizes, excluding directory/file links."""
    pending = [(root, first_part)]
    while pending:
        directory, first = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    name = first or entry.name
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # A writer may have published or compressed the file.
                    if entry.is_symlink() or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if stat.S_ISDIR(metadata.st_mode):
                        pending.append((entry.path, name))
                    elif stat.S_ISREG(metadata.st_mode):
                        yield name, metadata.st_size
        except FileNotFoundError:
            continue
