These two files are byte-for-byte copies of `watchdog_contract.py` and
`watchdog_service.py` from Green dev `fab35023ce76ec5ed01dcb1eacf40b3344e42e26`;
the same files also match released main `d6bc35d78d28b0f6fb451c4f1fa33d6ecae464ba`.
The PostgreSQL rollback regression
checks their SHA-256 hashes before executing the actual previous reader against
a snapshot written by the new service. The files contain no credentials or data.
