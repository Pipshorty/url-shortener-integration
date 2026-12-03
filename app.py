import os
import secrets
import sqlite3
import string
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, redirect, render_template_string, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash


class Database:
    def __init__(self, filename):
        # Remember where the SQLite database file is stored.
        self.filename = filename

    def connect(self):
        # Open the SQLite file so we can read or write rows.
        # SQLite needs foreign key checks enabled on each new connection.
        connection = sqlite3.connect(self.filename)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def create_tables(self):
        # closing() closes the database connection when the with block ends.
        # IF NOT EXISTS lets us start the app again with the same tables and data.
        #
        # The users table gives each account a unique ID and username.
        # The links table uses the short code as its primary key, so each code
        # can point to only one URL. The user_id records who saved that link.
        with closing(self.connect()) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS links (
                    code TEXT NOT NULL PRIMARY KEY,
                    long_url TEXT NOT NULL,
                    user_id INTEGER NOT NULL REFERENCES users(id)
                );
            """)


app = Flask(__name__)

# Flask uses this key to sign the session cookie so it can detect changes
# to the stored user ID. Use SECRET_KEY if it is set, or generate a random key.
# A newly generated key means users need to log in again after a restart.
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

# Use DATABASE_FILE when it is set. Otherwise, put shortener.db next to app.py.
database_file = os.environ.get("DATABASE_FILE") or Path(__file__).with_name("shortener.db")
database = Database(database_file)


# This is the HTML for the main page. Flask fills in values like {{ short_url }}
# from the route. The {% ... %} tags control which parts of the page appear.
# The input's name="url" is the key home() uses to read the submitted URL.
home_page = """
<h1>URL Shortener</h1>

<form method="post">
    <label for="url">Full URL</label>
    <input id="url" name="url" type="url" required>
    <button type="submit">Shorten URL</button>
</form>

{% if error %}
    <p>{{ error }}</p>
{% endif %}

{% if short_url %}
    <p>Short link: <a href="{{ short_url }}">{{ short_url }}</a></p>
{% endif %}

<h2>Your Links</h2>
<ul>
    {% for code, long_url in links %}
        {% set address = url_for("open_link", code=code, _external=True) %}
        <li>{{ long_url }} → <a href="{{ address }}">{{ address }}</a></li>
    {% else %}
        <li>You haven't saved any links yet.</li>
    {% endfor %}
</ul>

<form method="post" action="{{ url_for('logout') }}">
    <button type="submit">Log Out</button>
</form>
"""


# Both account pages use this form. The route passes in the title, which
# sets the heading, the button text, and the link to the other account page.
account_page = """
<h1>{{ title }}</h1>

<form method="post">
    <label for="username">Username</label>
    <input id="username" name="username" required>

    <label for="password">Password</label>
    <input id="password" name="password" type="password" required>

    <button type="submit">{{ title }}</button>
</form>

{% if message %}
    <p>{{ message }}</p>
{% endif %}

{% if title == "Log In" %}
    <a href="{{ url_for('register') }}">Create an account</a>
{% else %}
    <a href="{{ url_for('login') }}">Log in</a>
{% endif %}
"""


def valid_url(long_url):
    # Reject backslashes, whitespace, and control characters inside the URL.
    for character in long_url:
        if character == "\\" or character.isspace() or ord(character) < 32:
            return False

    try:
        # urlsplit() breaks the URL into parts. For https://www.geneva.edu,
        # the scheme is "https" and the hostname is "www.geneva.edu".
        # Reading parts.port also checks whether a supplied port is valid.
        parts = urlsplit(long_url)
        port = parts.port

        # Require a full web address that starts with http:// or https://.
        # A URL can leave the port out. If it includes one, reject port 0.
        if parts.scheme not in ("http", "https"):
            return False
        if not parts.hostname:
            return False
        if port == 0:
            return False

        return True
    except ValueError:
        # urlsplit() or parts.port can raise ValueError for malformed input.
        return False


def save_link(connection, long_url, user_id):
    characters = string.ascii_letters + string.digits

    # Keep trying until SQLite accepts a code that has not been used.
    while True:
        code = ""

        # Add one random letter or digit at a time until the code has 6 characters.
        # The underscore means we only need the loop to repeat six times.
        for _ in range(6):
            code += secrets.choice(characters)

        # The ? marks are placeholders. SQLite fills them with code, long_url,
        # and user_id in that order. If the code is already in the table,
        # ON CONFLICT skips the insert and the loop tries a new code.
        result = connection.execute(
            """
            INSERT INTO links (code, long_url, user_id)
            VALUES (?, ?, ?)
            ON CONFLICT(code) DO NOTHING
            """,
            (code, long_url, user_id)
        )

        # rowcount is 1 when SQLite added a row. commit() saves that change,
        # and return sends the new code back to home().
        if result.rowcount == 1:
            connection.commit()
            return code


@app.route("/", methods=["GET", "POST"])
def home():
    # The login route stores the user's ID in the session. If there is no ID,
    # send the visitor to the login page before showing the shortener.
    user_id = session.get("user_id")
    if user_id is None:
        return redirect(url_for("login"))

    # Start with a normal page response. Only fill in short_url or error
    # after the user submits the form.
    error = None
    short_url = None
    status = 200

    with closing(database.connect()) as connection:
        # GET loads the page. POST means the user clicked Shorten URL
        # and the browser sent the contents of the form.
        if request.method == "POST":
            # Read the field named "url". strip() removes whitespace
            # from the beginning and end of the submitted text.
            long_url = request.form.get("url", "").strip()

            if valid_url(long_url):
                # Save the original URL and get its new six-character code.
                # _external=True makes a full link with the host and port,
                # such as http://localhost:5001/aB3x9Z.
                code = save_link(connection, long_url, user_id)
                short_url = url_for("open_link", code=code, _external=True)
            else:
                # Show an error on the same page. HTTP 400 means the
                # submitted request contained invalid input.
                error = "Enter a full URL starting with http:// or https://."
                status = 400

        # WHERE user_id = ? keeps the list specific to the logged-in user.
        # Sort by descending rowid so recently added links show up first.
        # fetchall() collects the rows so the template can display them.
        links = connection.execute(
            """
            SELECT code, long_url
            FROM links
            WHERE user_id = ?
            ORDER BY rowid DESC
            """,
            (user_id,)
        ).fetchall()

    # Pass the saved links and any result from the form to the HTML template.
    return render_template_string(
        home_page, links=links, short_url=short_url, error=error
    ), status


@app.route("/register", methods=["GET", "POST"])
def register():
    # A GET request displays the registration form.
    if request.method == "GET":
        return render_template_string(account_page, title="Create Account")

    # A POST request submits the new username and password.
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")

    if not username or not password:
        return render_template_string(
            account_page,
            title="Create Account",
            message="Enter a username and password."
        ), 400

    # Store a password hash in SQLite. During login, Werkzeug can use the
    # saved hash to check whether the entered password matches.
    password_hash = generate_password_hash(password)

    # If someone already has this username, SQLite skips the insert.
    with closing(database.connect()) as connection:
        result = connection.execute(
            """
            INSERT INTO users (username, password_hash)
            VALUES (?, ?)
            ON CONFLICT(username) DO NOTHING
            """,
            (username, password_hash)
        )
        connection.commit()

    # If zero rows were added, show that the username is taken.
    # HTTP 409 means the request conflicts with data that already exists.
    if result.rowcount == 0:
        return render_template_string(
            account_page,
            title="Create Account",
            message="That username is already taken."
        ), 409

    # HTTP 303 tells the browser to load the login page with a GET.
    return redirect(url_for("login"), code=303)


@app.route("/login", methods=["GET", "POST"])
def login():
    # A GET request displays the login form.
    if request.method == "GET":
        return render_template_string(account_page, title="Log In")

    # A POST request contains the username and password from the form.
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")

    # Look up the account by username. fetchone() gives us one row,
    # or None if there is no matching username.
    with closing(database.connect()) as connection:
        user = connection.execute(
            "SELECT id, password_hash FROM users WHERE username = ?",
            (username,)
        ).fetchone()

    if user is not None:
        # The two variables match the order of the columns in SELECT.
        user_id, password_hash = user

        if check_password_hash(password_hash, password):
            # Start with an empty session, then remember who logged in.
            # home() uses this ID to show the user's own saved links.
            session.clear()
            session["user_id"] = user_id
            return redirect(url_for("home"), code=303)

    # Show the same message for an unknown username and a wrong password.
    return render_template_string(
        account_page,
        title="Log In",
        message="Incorrect username or password."
    ), 401


@app.post("/logout")
def logout():
    # Remove the user ID from the session and go back to the login page.
    session.clear()
    return redirect(url_for("login"), code=303)


@app.get("/<code>")
def open_link(code):
    # Flask passes the part after the slash into the code parameter.
    # For example, visiting /aB3x9Z gives this function code="aB3x9Z".
    # The lookup uses only the code, so a shared link can open without a login.
    with closing(database.connect()) as connection:
        link = connection.execute(
            "SELECT long_url FROM links WHERE code = ?",
            (code,)
        ).fetchone()

    # fetchone() returns None if the database does not have that code.
    if link is None:
        return "Short link not found.", 404

    # The query selected one column, so link[0] holds the original URL.
    # A 302 response tells the browser where to go next.
    long_url = link[0]
    return redirect(long_url, code=302)


@app.errorhandler(sqlite3.Error)
def database_error(error):
    # Log the SQLite error in the terminal so we can troubleshoot it.
    # Show the visitor a short message with an HTTP 500 response.
    app.logger.error("Database error: %s", error)
    return "Could not save or load your data. Please try again.", 500


if __name__ == "__main__":
    # This block runs when we start the file directly with python app.py.
    # The Docker demo command imports app and database, then calls
    # create_tables() and app.run() itself.
    database.create_tables()
    app.run(host=os.environ.get("APP_HOST", "127.0.0.1"))