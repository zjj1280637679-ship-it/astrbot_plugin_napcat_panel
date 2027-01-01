"""Only plugin-authored codes and text may cross the tool boundary."""


class _Coded:
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class Fault(_Coded, ValueError):
    """Bad input or invalid content. Never interpolate an upstream exception."""


class LookupFault(_Coded, LookupError):
    """Source lookup failure. Preserve existing fallback and inbox retry paths."""
