import py_compile, sys
try:
    py_compile.compile(r"D:\hydraulic_engineering_database\src\sanitize.py", doraise=True)
    print("OK: sanitize.py syntax valid")
except py_compile.PyCompileError as e:
    print(f"ERROR: {e}")
    sys.exit(1)
