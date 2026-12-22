"""
Test-only credentials.

These values exist solely inside the disposable pytest process. They are NOT the
platform's configured local accounts and must never be reused outside the test suite.
"""

TEST_ADMIN_USERNAME = "admin"
TEST_ADMIN_PASSWORD = "pytest-admin-passphrase-not-real-7Qx!"
