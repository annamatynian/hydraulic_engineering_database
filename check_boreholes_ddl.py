import sqlite3
conn = sqlite3.connect('db/hydro.db')
sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='Boreholes'").fetchone()
print(sql[0])
conn.close()
