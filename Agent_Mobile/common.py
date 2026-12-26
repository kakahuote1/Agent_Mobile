class Halt(Exception):
    """An expected refusal, stale observation or transport error."""


class Lost(Halt):
    """The transport was lost. Do not retry an action automatically."""


class Refused(Halt):
    """The device rejected the command before dispatching any input."""
