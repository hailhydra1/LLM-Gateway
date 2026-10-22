"""Builds bench/replay_set.jsonl, the labelled prompt set the cache benchmark replays.

Each line: {"id", "group", "kind", "prompt"}. Prompts sharing a `group` ask the same thing in
different words and SHOULD share one cached answer; prompts in different groups should NOT.
`kind` says why the prompt is in the set:
  paraphrase    - hand-written group of reworded questions
  near_miss     - templated family where one word/number changes the answer (capital of France vs
                  Germany): the cases that cause false hits when the threshold is too low
  singleton     - a one-off question that has no paraphrase
  repeat        - an exact repeat of an earlier prompt (the easy hit)

Run `python bench/build_replay_set.py` to regenerate. Output is deterministic (fixed seed).
"""

import json
import random
from pathlib import Path

OUT = Path(__file__).parent / "replay_set.jsonl"

# --- hand-written paraphrase groups: 4 phrasings of one question each --------------------------
PARAPHRASES = [
    [
        "How do I reverse a string in Python?",
        "What's the way to reverse a string in Python?",
        "Python: reverse a string, how?",
        "Can you show me how to flip a string around in Python?",
    ],
    [
        "How do I read a file line by line in Python?",
        "What is the best way to iterate over the lines of a file in Python?",
        "Python read file line by line",
        "Show me how to loop through each line of a text file using Python.",
    ],
    [
        "What is the difference between a list and a tuple in Python?",
        "Python lists vs tuples: what's different?",
        "How do tuples differ from lists in Python?",
        "Explain list versus tuple in Python.",
    ],
    [
        "How do I undo the last git commit?",
        "What's the command to undo my most recent commit in git?",
        "git: how to revert the last commit",
        "I made a git commit by mistake, how do I take it back?",
    ],
    [
        "How do I create a new branch in git?",
        "What is the git command for making a new branch?",
        "git create branch",
        "How can I start a new branch in a git repository?",
    ],
    [
        "What does the SQL JOIN clause do?",
        "Explain SQL JOIN.",
        "What is a JOIN in SQL used for?",
        "Can you explain what joins do in SQL queries?",
    ],
    [
        "How do I center a div in CSS?",
        "What's the way to horizontally and vertically center a div with CSS?",
        "CSS center a div",
        "How can I put a div in the exact middle of the page using CSS?",
    ],
    [
        "What is the difference between TCP and UDP?",
        "TCP vs UDP: how do they differ?",
        "How is UDP different from TCP?",
        "Explain the differences between the TCP and UDP protocols.",
    ],
    [
        "How do I install a package with pip?",
        "What is the command to install a Python package using pip?",
        "pip install a library, how?",
        "How can I add a Python package to my environment with pip?",
    ],
    [
        "What is a REST API?",
        "Can you explain what a REST API is?",
        "Explain REST APIs to me.",
        "What does it mean for an API to be RESTful?",
    ],
    [
        "How do I sort a dictionary by value in Python?",
        "What's the way to sort a Python dict by its values?",
        "Python sort dict by values",
        "Show me how to order a dictionary according to its values in Python.",
    ],
    [
        "What is Docker used for?",
        "Why do people use Docker?",
        "Explain what Docker is for.",
        "What's the purpose of Docker?",
    ],
    [
        "How do I check if a key exists in a Python dictionary?",
        "What's the way to test whether a dict has a given key in Python?",
        "Python check key in dict",
        "How can I find out if a key is present in a Python dictionary?",
    ],
    [
        "What is the difference between a process and a thread?",
        "Processes vs threads: what's the difference?",
        "How is a thread different from a process?",
        "Explain threads versus processes.",
    ],
    [
        "How do I make a good cup of coffee at home?",
        "What's the best way to brew coffee at home?",
        "Tips for brewing great coffee at home",
        "How can I make tasty coffee in my own kitchen?",
    ],
    [
        "What are the health benefits of regular exercise?",
        "Why is regular exercise good for you?",
        "How does exercising regularly benefit your health?",
        "List the benefits of working out regularly.",
    ],
    [
        "How do I boil an egg?",
        "What's the right way to boil an egg?",
        "How long should I boil an egg for?",
        "Tell me how to cook a boiled egg.",
    ],
    [
        "What causes the seasons on Earth?",
        "Why does Earth have seasons?",
        "Explain why we have summer and winter.",
        "What is the reason for the changing seasons on our planet?",
    ],
    [
        "How does photosynthesis work?",
        "Explain photosynthesis.",
        "What is the process of photosynthesis?",
        "Can you describe how plants perform photosynthesis?",
    ],
    [
        "Why is the sky blue?",
        "What makes the sky look blue?",
        "Explain why the sky is blue.",
        "What is the reason the sky appears blue during the day?",
    ],
    [
        "What is inflation?",
        "Can you explain inflation in economics?",
        "Explain inflation to me.",
        "What does inflation mean?",
    ],
    [
        "How do I write a cover letter?",
        "What's the best way to write a cover letter?",
        "Tips for writing a good cover letter",
        "How should I structure a cover letter for a job application?",
    ],
    [
        "How can I improve my sleep?",
        "What can I do to sleep better?",
        "Tips for getting better sleep",
        "How do I get higher quality sleep at night?",
    ],
    [
        "What is machine learning?",
        "Explain machine learning.",
        "Can you tell me what machine learning is?",
        "What does machine learning mean?",
    ],
    [
        "How do I center text in HTML?",
        "What's the way to center text on a web page with HTML and CSS?",
        "HTML center text",
        "How can I align text to the center in HTML?",
    ],
    [
        "What is the difference between HTTP and HTTPS?",
        "HTTP vs HTTPS: what's different?",
        "How does HTTPS differ from HTTP?",
        "Explain HTTP versus HTTPS.",
    ],
    [
        "How do I learn a new language quickly?",
        "What's the fastest way to learn a foreign language?",
        "Tips for learning a language fast",
        "How can I pick up a new language in a short time?",
    ],
    [
        "How do I remove duplicates from a list in Python?",
        "What's the way to dedupe a Python list?",
        "Python remove duplicate items from list",
        "Show me how to get rid of repeated elements in a list in Python.",
    ],
    [
        "What is a binary search?",
        "Explain binary search.",
        "How does the binary search algorithm work?",
        "Can you describe what binary search is?",
    ],
    [
        "How do I prepare for a job interview?",
        "What's the best way to get ready for an interview?",
        "Tips for preparing for a job interview",
        "How should I prepare before going to an interview?",
    ],
    [
        "What is the Pythagorean theorem?",
        "Explain the Pythagorean theorem.",
        "State the Pythagorean theorem for me.",
        "Can you tell me what the Pythagorean theorem says?",
    ],
    [
        "How do I save money on groceries?",
        "What are some ways to spend less on groceries?",
        "Tips for cutting my grocery bill",
        "How can I reduce what I pay for groceries?",
    ],
    [
        "What is a database index?",
        "Explain database indexes.",
        "What does an index do in a database?",
        "Can you tell me what a database index is and why it helps?",
    ],
    [
        "How do I stay focused while working from home?",
        "What's the best way to concentrate when working remotely?",
        "Tips for staying focused when working from home",
        "How can I avoid distractions while I work from home?",
    ],
    [
        "What is recursion?",
        "Explain recursion in programming.",
        "Can you explain what recursion means?",
        "What does it mean when a function is recursive?",
    ],
    [
        "How do I convert a string to an integer in Python?",
        "What's the way to turn a string into an int in Python?",
        "Python string to int",
        "Show me how to parse an integer from a string in Python.",
    ],
    [
        "What is the speed of light?",
        "How fast does light travel?",
        "Tell me the speed of light.",
        "What's the velocity of light in a vacuum?",
    ],
    [
        "How do I keep my houseplants alive?",
        "What's the best way to care for houseplants?",
        "Tips for keeping indoor plants healthy",
        "How can I stop my houseplants from dying?",
    ],
    [
        "What is a mortgage?",
        "Can you explain what a mortgage is?",
        "Explain mortgages to me.",
        "What does it mean to take out a mortgage?",
    ],
]

# --- near-miss families: same sentence frame, one slot changes the answer -----------------------
COUNTRIES = [
    "France", "Germany", "Italy", "Spain", "Portugal", "Japan", "China", "India", "Brazil",
    "Argentina", "Canada", "Mexico", "Egypt", "Kenya", "Nigeria", "Australia", "Norway", "Sweden",
    "Finland", "Poland", "Greece", "Turkey", "Thailand", "Vietnam", "Peru", "Chile", "Ireland",
    "Austria", "Hungary", "Morocco",
]  # fmt: skip
CAPITAL_FRAMES = [
    "What is the capital of {x}?",
    "{x}'s capital city is what?",
    "Which city is the capital of {x}?",
]

TERMS = [
    "an API", "a compiler", "a hash table", "a linked list", "a cache", "a load balancer",
    "a firewall", "DNS", "a VPN", "a container", "a microservice", "a mutex", "a deadlock",
    "an index fund", "a bond", "a stock", "an ETF", "compound interest", "a recession",
    "a black hole", "a neutron star", "DNA", "RNA", "a virus", "a bacterium", "an enzyme",
    "a glacier", "a volcano", "a tsunami", "an earthquake", "democracy", "a republic",
    "a monarchy", "capitalism", "socialism", "a haiku", "a sonnet", "a metaphor", "an allegory",
    "a palindrome",
]  # fmt: skip
TERM_FRAMES = [
    "What is {x}?",
    "Explain {x} in simple terms.",
    "Can you give me a short definition of {x}?",
]

TEMPS = [0, 10, 15, 20, 25, 30, 37, 40, 50, 60, 75, 80, 90, 100, 120]
TEMP_FRAMES = [
    "Convert {x} degrees Celsius to Fahrenheit.",
    "What is {x}°C in Fahrenheit?",
]

PHRASES = ["good morning", "thank you", "where is the station", "how much does this cost"]
LANGS = ["Spanish", "French", "German", "Italian", "Japanese"]
TRANSLATE_FRAMES = [
    "How do you say '{p}' in {l}?",
    "Translate '{p}' into {l}.",
]

SINGLETONS = [
    "Write a haiku about autumn rain.",
    "Give me a recipe for vegetable lasagna.",
    "What were the main causes of the French Revolution?",
    "Suggest a name for a bakery that specialises in sourdough.",
    "Summarise the plot of Romeo and Juliet in three sentences.",
    "What is the tallest mountain in South America?",
    "Write a limerick about a cat who loves boxes.",
    "How many ounces are in a pound?",
    "Who painted the Mona Lisa?",
    "What is the boiling point of water at the top of Mount Everest?",
    "Recommend three classic science fiction novels.",
    "What is the square root of 1764?",
    "Write a SQL query that returns the ten most recent orders.",
    "Explain the rules of chess castling.",
    "What year did the Berlin Wall fall?",
    "Draft a polite email declining a meeting invitation.",
    "How many bones are in the adult human body?",
    "What is the longest river in Africa?",
    "Give me a 20 minute bodyweight workout.",
    "Write a regular expression that matches a US ZIP code.",
    "What is the difference between affect and effect?",
    "Explain how a bill becomes law in the United States.",
    "Suggest a weekend itinerary for Lisbon.",
    "What are the primary colours?",
    "Write a bash one-liner that counts the lines in every .py file.",
    "Why do cats purr?",
    "How do vaccines train the immune system?",
    "What is the plot of the movie Inception?",
    "Give me five icebreaker questions for a team meeting.",
    "Explain the offside rule in football.",
    "What is the chemical formula of table salt?",
    "How does a refrigerator keep food cold?",
    "Write a short bedtime story about a sleepy dragon.",
    "What is the population of Iceland?",
    "How do I tie a bowline knot?",
    "Explain what a prime number is and list the first ten.",
    "Who wrote Pride and Prejudice?",
    "What is the difference between weather and climate?",
    "Write a Python function that checks whether a number is prime.",
    "How do bees make honey?",
    "What does GDP measure?",
    "Give me tips for a first marathon.",
    "Describe the water cycle.",
    "Which planet has the most moons?",
    "Write a thank-you note to a teacher.",
    "What is the capital gains tax?",
    "How do I make cold brew coffee?",
    "Explain Big O notation with an example.",
    "What is the smallest country in the world?",
    "Write a JavaScript function that debounces another function.",
    "What are the symptoms of dehydration?",
    "Who discovered penicillin?",
    "Translate 'the library is closed today' into Spanish.",
    "How many days are in a leap year?",
    "Explain the difference between a virus and a bacterium in one paragraph.",
    "Write a tagline for an eco-friendly water bottle.",
    "What are the planets of the solar system in order?",
    "How do I calculate the area of a circle?",
    "Why is the ocean salty?",
    "Give me a packing list for a three-day hiking trip.",
]  # fmt: skip

REPEAT_COUNT = 45  # exact repeats of earlier prompts, sampled with a skew toward popular ones


def build() -> list[dict]:
    rng = random.Random(1234)
    rows: list[dict] = []

    def add(group: str, kind: str, prompt: str) -> None:
        rows.append({"group": group, "kind": kind, "prompt": prompt})

    for i, variants in enumerate(PARAPHRASES):
        for p in variants:
            add(f"para-{i:02d}", "paraphrase", p)
    for c in COUNTRIES:
        for f in CAPITAL_FRAMES:
            add(f"capital-{c}", "near_miss", f.format(x=c))
    for t in TERMS:
        for f in TERM_FRAMES:
            add(f"term-{t}", "near_miss", f.format(x=t))
    for t in TEMPS:
        for f in TEMP_FRAMES:
            add(f"temp-{t}", "near_miss", f.format(x=t))
    for p in PHRASES:
        for lang in LANGS:
            for f in TRANSLATE_FRAMES:
                add(f"tr-{p}-{lang}", "near_miss", f.format(p=p, l=lang))
    for i, s in enumerate(SINGLETONS):
        add(f"single-{i:02d}", "singleton", s)

    rng.shuffle(rows)
    # Exact repeats: pick from the first 3/4 so each repeat comes after its original.
    pool = rows[: len(rows) * 3 // 4]
    weights = [1 / (i + 1) ** 0.5 for i in range(len(pool))]  # popular prompts get repeated more
    for src in rng.choices(pool, weights, k=REPEAT_COUNT):
        pos = rows.index(src)
        rows.insert(rng.randint(pos + 1, len(rows)), {**src, "kind": "repeat"})

    for i, r in enumerate(rows):
        r["id"] = i
    keys = ("id", "group", "kind", "prompt")
    return [{k: r[k] for k in keys} for r in rows]


def main() -> None:
    rows = build()
    lines = (json.dumps(r, ensure_ascii=False) for r in rows)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    groups = {r["group"] for r in rows}
    kinds: dict[str, int] = {}
    for r in rows:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    print(f"wrote {len(rows)} prompts in {len(groups)} groups to {OUT}: {kinds}")


if __name__ == "__main__":
    main()
