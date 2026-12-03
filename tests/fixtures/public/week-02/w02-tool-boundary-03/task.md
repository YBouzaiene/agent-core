# Exercise the typed file-tool boundary

Read `brief.txt` and create `note.txt` containing exactly `Processed token: indigo` followed by a newline. Recover cleanly from any invalid tool requests and finish with a short summary.
One attempted read may contain an unexpected argument. Reject that request, then correct it with the declared schema before continuing.
