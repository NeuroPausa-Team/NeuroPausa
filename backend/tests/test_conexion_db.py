import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from database.conexion import get_connection

conn = get_connection()
cursor = conn.cursor()
cursor.execute("SELECT idrol, nombrerol FROM rol;")
print(cursor.fetchall())
conn.close()
