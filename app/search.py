"""Read what someone typed into a bill search box: the member's votes or Bill Search."""

from ingest.bills import bill_for

# The longest search the box accepts, in characters.
MAX_LENGTH = 200

# The most digits a bill number can have. The highest stored is H.R. 11466
# (119th Congress, December 2026). A longer number can't be a bill, and would
# not fit the database's integer column, so it is searched for as words.
MAX_BILL_DIGITS = 5

# The words of a search as a Postgres text-search query, for SQL that has the
# words as %(words)s. websearch_to_tsquery reads them as a search box would
# (a minus sign leaves a word out, quotes keep a phrase) and trims each word
# to its stem, so 'veterans' finds 'veteran'. regexp_replace then adds :* to
# every word, making it match any word that starts with it: 'richar' finds
# 'Richard', so a half-typed or half-remembered word still finds bills as the
# visitor types. Words like 'the' alone leave an empty query, which matches
# nothing.
WORDS_QUERY = (
    "regexp_replace(websearch_to_tsquery('english', %(words)s)::text,"
    " '(''[^'']*'')', '\\1:*', 'g')::tsquery"
)

# Whether a bill's titles have the words: the title it is stored under, or
# any other title it has gone by (bill_titles). SQL that uses it calls the
# bill b.
TITLE_MATCH = f"""
(b.title_search @@ {WORDS_QUERY}
 OR EXISTS (
     SELECT 1
     FROM bill_titles t
     WHERE t.bill_id = b.id
       AND t.title_search @@ {WORDS_QUERY}
 ))
"""

# Whether any stored version of a bill's official summary has the words.
# Every version counts, as every title does, and the bill tile shows them all.
SUMMARY_MATCH = f"""
EXISTS (
    SELECT 1
    FROM bill_summaries s
    WHERE s.bill_id = b.id
      AND s.summary_search @@ {WORDS_QUERY}
)
"""


def read_search(text: str) -> dict:
    """Return the bill type, bill number and words a search asks for.

    A bill as Congress writes it, such as 'H.R. 2102', 'HR 2102' or 'hr2102',
    gives its type and number. A number alone, such as '2102', gives only the
    number, so it matches a bill of any type. Either number has at most
    MAX_BILL_DIGITS digits. Anything else is words to look for in bill titles
    and official summaries. Each part not asked for is
    None, and an empty search asks for nothing.
    """
    found = {"bill_type": None, "bill_number": None, "words": None}
    text = " ".join(text.split())
    if not text:
        return found

    # Only the digits 0 to 9: isdigit() alone also takes '²' and other
    # digits int() can't read, or reads but nobody types for a bill.
    if text.isascii() and text.isdigit():
        if len(text) <= MAX_BILL_DIGITS:
            return found | {"bill_number": int(text)}
        return found | {"words": text}

    bill = bill_for(text)
    if bill is not None and bill[1] < 10**MAX_BILL_DIGITS:
        bill_type, bill_number = bill
        return found | {"bill_type": bill_type, "bill_number": bill_number}

    return found | {"words": text}
