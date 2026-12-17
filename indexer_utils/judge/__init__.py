"""The recommendation judge: one LLM verdict per candidate, from evidence.

The judge sees what the user did with titles like the candidate (the most
similar ones they added and skipped), their record with its people and
franchise, how often they add what they're offered, TMDB's facts and the web
buzz, and returns one of four verdicts with a reason. See ``judge.md``.
"""
