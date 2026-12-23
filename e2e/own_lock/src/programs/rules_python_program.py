import from_rules_python

with open(__file__.replace(".py", ".txt"), encoding="utf-8") as file:
    NAME = file.read().strip()

if __name__ == "__main__":
    print(from_rules_python.NAME)
