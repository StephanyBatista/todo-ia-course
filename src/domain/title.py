MAX_TITLE_LENGTH = 200


def normalize_title(title: str) -> str:
    title = title.strip()
    if not 1 <= len(title) <= MAX_TITLE_LENGTH:
        raise ValueError(f"Title must have 1 to {MAX_TITLE_LENGTH} characters.")
    return title
