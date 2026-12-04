# 15. Keeping a resumed session writable

A Wren session is a sequence of JSON records, one per line. A crash can interrupt the final record halfway through a UTF-8 character. Reading one binary line at a time lets the loader recover every complete record and remember the byte offset where the damaged one began.

Recovery matters on the next write too. Appending a message after a broken record would move the damage into the middle of the file. The writer checks the current tail before appending. It uses `file.truncate(tail)` for an incomplete final JSON record and adds a newline when the last record is complete but lacks its delimiter. On macOS and Linux a file lock keeps two writers from repairing the tail at the same time.

Two projects can have session folder names that differ only in punctuation before Wren sanitizes them. The picker now compares the working directory saved in the transcript with the active project. Older transcripts without that field remain available.

The same audit narrowed “always allow” to ordinary edits, bounded subprocess output while it is being read, and made file searches and listings check for cancellation during traversal. An oversized reply reservation now leaves automatic compaction to an explicit context budget. `/usage` explains when the reply reserve and margin consume the window.

To try the recovery cases in a temporary project, run `pytest tests/test_sessions.py -k "repairs_only or colliding"`. The tests cover an interrupted UTF-8 character and a complete record missing only its newline. A malformed line ending in a newline is reported as damaged. A complete JSON message with an unfamiliar block type is also preserved, even when the final newline is missing.
