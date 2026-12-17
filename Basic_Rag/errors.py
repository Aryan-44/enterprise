class ApiError(Exception):
    """An error with a status code, a stable error_code and a message meant for users."""

    def __init__(self, status_code, error_code, message, headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.headers = headers or {}
