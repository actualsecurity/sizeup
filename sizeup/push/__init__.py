"""Alerts to the department's iPhone app (#563, docs/mobile-api.md section 4.3): APNs through Amazon SNS.

    sns.py       the SNS client and the two platform applications (optional environment variables: none = off)
    store.py     phones, each person's choices, what was composed and the outbox, in hub.sqlite (made on first use)
    sources.py   what is alert-worthy now, read from the CAD's own tables; the only place a push's text is made
    payload.py   one outbox row -> the APNs payload and the SNS message attributes
    service.py   registration, the watcher and the outbox
    wire.py      the hub's hook (sizeup/app.py make_server)

Nothing on a dispatch, console or ntfy path waits for this package: it reads what they wrote, on its own thread. The
CAD's connection only sets the watcher's event after a commit (service.py wake), so it looks at once."""
