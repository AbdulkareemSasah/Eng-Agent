"""The conversation layer's refusal: a read or write that is not done, said in one plain sentence."""


class ReadRefusedError(Exception):
    """A read or write that is not done, said in one plain sentence."""


__all__ = ["ReadRefusedError"]


class MemoryRefusedError(Exception):
    """A change to the project memory that cannot be made, said in one sentence."""
