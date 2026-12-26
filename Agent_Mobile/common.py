class Halt(Exception):
    """An expected refusal, stale observation or transport error."""


class Lost(Halt):
    """The transport was lost. Do not retry an action automatically."""


class DeviceChanged(Lost):
    """The selected ADB transport changed during an operation."""


class Refused(Halt):
    """The device rejected the command before dispatching any input."""


class CaptureChanged(Halt):
    """A read-only capture lost its page. Never expose the discarded pixels."""
