"""Convert a flat person record to the demo nested representation."""


def convert(record):
    identifier = record["person_id"]
    name = record["name"]
    postal_code = record["postal_code"]
    if not isinstance(identifier, str) or not identifier.isascii() or not identifier.isdecimal():
        raise ValueError("person_id must be an ASCII decimal string")
    if not isinstance(name, str) or not isinstance(postal_code, str):
        raise TypeError("name and postal_code must be strings")
    return {"id": int(identifier), "profile": {"name": name, "postal_code": postal_code}}
