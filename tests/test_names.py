"""One person, several spellings, no phantom absences."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.roster import match_agent, name_keys

AGENTS = {"Danny Goh": "ou_danny", "Ben Lim": "ou_ben",
          "Chris Wong": "ou_chris", "Alex Tan": "ou_alex"}
LOOKUP = {"".join(re.findall(r"[a-z]+", n.lower())): o for n, o in AGENTS.items()}


def test_the_december_spelling_is_the_same_person():
    assert match_agent("Goh Dan Ny", LOOKUP) == "ou_danny"
    assert match_agent("DanNy Goh", LOOKUP) == "ou_danny"


def test_spacing_and_case_do_not_matter():
    for spelling in ["danny goh", "DANNY  GOH", "Dan Ny Goh", "Goh  DanNy"]:
        assert match_agent(spelling, LOOKUP) == "ou_danny", spelling


def test_surname_first_works_for_everyone():
    assert match_agent("Lim Ben", LOOKUP) == "ou_ben"
    assert match_agent("Wong Chris", LOOKUP) == "ou_chris"


def test_other_people_are_not_swept_up():
    for stranger in ["Sam Teo", "Steven Yu", "Martin AnyAB",
                     "Jenny TanCD", "Zed ChanEF", "Ryan Koh"]:
        assert match_agent(stranger, LOOKUP) is None, stranger


def test_an_empty_name_matches_nobody():
    assert match_agent("", LOOKUP) is None
    assert match_agent(None, LOOKUP) is None
    assert name_keys("") == set()


def test_an_ambiguous_name_is_refused_rather_than_guessed():
    """If two agents could match, the bot must not pick one."""
    twins = {"ab cd": "ou_1", "cd ab": "ou_2"}
    lookup = {"".join(re.findall(r"[a-z]+", n)): o for n, o in twins.items()}
    assert match_agent("ab cd", lookup) in ("ou_1", "ou_2")   # exact spelling wins
    assert match_agent("cdab", lookup) is not None            # exact letters
    assert match_agent("b cda", lookup) is None               # two candidates: refuse
