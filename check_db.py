import sqlite3
conn = sqlite3.connect('db/hydro.db')
print('=== TRIGGERS ===')
for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall():
    print(r)
print('=== ALL OBJECTS ===')
for r in conn.execute("SELECT type, name FROM sqlite_master ORDER BY type, name").fetchall():
    print(r)
conn.close()
