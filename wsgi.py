from app import app, database

# Create the MySQL tables if they do not already exist.
database.create_tables()