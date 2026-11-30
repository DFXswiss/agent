"""Dedicated Macs (ADR-112; docs/platform/spec/17-dedicated-mac.md).

A session orders a whole physical Mac of the device's stock like a work VM (`mac.request`), works on it with the work
VM tools and `target: "mac"`, and gives it back (`mac.release`, idle, expiry, session end, task close, credit). A box
is erased and verified before the next task gets it. The box holds no platform key: the runner steers it over SSH.
"""
