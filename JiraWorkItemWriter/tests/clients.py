"""The one place tests build a client for the Flask app.

The app only answers requests that come from its own pages: a localhost Host and, for /api routes, the per-run token
(see app.protect). A test client plays "the app's own page", so it carries the token. Tests of the protection itself
ask for `token=False` or build their own requests.
"""


def api_client(flask_app, token: bool = True):
    client = flask_app.test_client()
    if token:
        client.environ_base["HTTP_X_JWI_TOKEN"] = flask_app.config["API_TOKEN"]
    return client
