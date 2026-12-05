class LibraryError(Exception):
    status_code = 409

    def __init__(self, message: str, **context) -> None:
        super().__init__(message)
        self.message = message
        self.context = context


class NotFound(LibraryError):
    status_code = 404


class Forbidden(LibraryError):
    status_code = 403


class InvalidInput(LibraryError):
    status_code = 422
