"""Every kind of event with its code; a code is stored in rows and never given twice."""

KINDS = {
    "task.created": 11,
    "task.closed": 12,
    "device.joined": 13,
    "address.changed": 14,
    "deploy.signed": 15,
    "deploy.refused": 16,
}
