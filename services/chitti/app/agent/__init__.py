"""Chitti's agent: one model on Sarvam, calling the Register's assistant reads as tools.

The older pipeline (``app.pipeline``) plans a query through seven model stages; a status
question ("what is Bhavana handling?") does not need a plan, it needs the right read. The
agent hands the model a small set of deterministic, RBAC-checked tools and lets it pick:
one fast call decides which reads to make, the reads run in parallel as the caller, and a
second call writes the answer — streamed, in the language the user wrote in.
"""
