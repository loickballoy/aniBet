"""
Daily puzzles : trivia (soumission unique) et silhouette (essais progressifs).
Les deux partagent la logique streak/récompense via les fonctions SQL
fn_submit_trivia_attempt / fn_submit_silhouette_guess.
"""

from datetime import date as date_type

from psycopg.types.json import Json

from app.db import pool
from app.models.daily import DailyChallenge, Streak
from app.utils import trivia_scheduler

import re
import unicodedata

TRIVIA_REWARD = 200
SILHOUETTE_REWARD = 150
MAX_SILHOUETTE_GUESSES = 3

# Solved = au moins 3/5 bonnes réponses. Un score parfait (5/5) rapporterait
# plus de points via difficulty_weight, mais exiger 5/5 pour garder son
# streak serait trop punitif vu que certaines questions sont volontairement
# difficiles — ajuste cette constante si besoin après avoir observé les
# vrais taux de réussite.
TRIVIA_PASS_THRESHOLD = 3

def matches_answer(user_input: str, expected: str) -> bool:
    def normalize(value: str) -> str:
        value = unicodedata.normalize("NFD", value)
        value = "".join(
            char for char in value
            if unicodedata.category(char) != "Mn"
            and not unicodedata.category(char).startswith("P")
        )
        return " ".join(value.lower().split())

    user_input = normalize(user_input)
    expected = expected.strip()

    # Sépare le nom principal des alias entre parenthèses
    match = re.fullmatch(r"(.+?)(?:\s*\((.*?)\))?", expected)

    if not match:
        return False

    main_name = match.group(1)
    aliases = match.group(2)

    # Le nom complet est toujours accepté, même s'il fait une ou deux lettres.
    if user_input == normalize(main_name):
        return True

    # "Ichigo Kurosaki" -> "ichigo", "kurosaki" (un prénom ou un nom seul)
    name_parts = [
        normalize(part)
        for part in main_name.split()
    ]

    # L'utilisateur peut donner le prénom OU le nom
    if user_input and user_input in [part for part in name_parts if len(part) >= 3]:
        return True

     # "Trafalgar D. Water Law, Tra-Guy"
    if aliases:
        for alias in aliases.split(","):
            if user_input == normalize(alias):
                return True

    return False

def _select_challenge(challenge_date: date_type) -> dict | None:
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, challenge_date, type, content, created_at FROM daily_challenges WHERE challenge_date = %s",
                (challenge_date,),
            )
            return cur.fetchone()


def get_challenge_for_date(challenge_date: date_type) -> DailyChallenge | None:
    """Version publique — ne renvoie jamais la colonne answer. Les jours de
    trivia (lun/mer/ven/dim) sans challenge programmé, la trivia est générée
    à la volée depuis la banque de questions."""
    row = _select_challenge(challenge_date)
    if row is None and trivia_scheduler.is_trivia_day(challenge_date):
        # Re-sélection même si on n'a rien créé : un autre worker a pu gagner la course.
        trivia_scheduler.ensure_trivia_for(challenge_date)
        row = _select_challenge(challenge_date)
    return DailyChallenge(**row) if row else None


def _get_answer_for_challenge(challenge_id: int) -> dict:
    """Privé — jamais exposé via une route publique."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT answer FROM daily_challenges WHERE id = %s", (challenge_id,))
            row = cur.fetchone()
    if row is None:
        raise ValueError("Challenge not found")
    return row["answer"]


def create_challenge(challenge_date: date_type, type_: str, content: dict, answer: dict) -> DailyChallenge:
    """ValueError si un challenge existe déjà à cette date (manuel ou trivia auto)."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM daily_challenges WHERE challenge_date = %s", (challenge_date,))
            if cur.fetchone():
                raise ValueError(
                    "A challenge is already scheduled for this date — delete it first "
                    "(trivia days are auto-filled from the question bank)"
                )
            cur.execute(
                """
                INSERT INTO daily_challenges (challenge_date, type, content, answer)
                VALUES (%s, %s, %s, %s)
                RETURNING id, challenge_date, type, content, created_at
                """,
                (challenge_date, type_, Json(content), Json(answer)),
            )
            row = cur.fetchone()
        conn.commit()
    return DailyChallenge(**row)


def get_existing_attempt(user_id: int, challenge_id: int) -> dict | None:
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM daily_attempts WHERE user_id = %s AND challenge_id = %s",
                (user_id, challenge_id),
            )
            return cur.fetchone()


def grade_trivia(challenge: DailyChallenge, answers: list[int]) -> dict:
    """Corrige une trivia SANS rien enregistrer (utilisé par les joueurs
    connectés ET les invités)."""
    correct_indices = _get_answer_for_challenge(challenge.id)["correct_indices"]
    if len(answers) != len(correct_indices):
        raise ValueError(f"Expected {len(correct_indices)} answers, got {len(answers)}")

    weights = [q["difficulty_weight"] for q in challenge.content["questions"]]
    correct_count = 0
    score = 0
    for given, correct, weight in zip(answers, correct_indices, weights):
        if given == correct:
            correct_count += 1
            score += weight

    return {
        "score": score,
        "correct_count": correct_count,
        "solved": correct_count >= TRIVIA_PASS_THRESHOLD,
        "correct_indices": correct_indices,
        "correct": [given == correct for given, correct in zip(answers, correct_indices)],
    }


def check_silhouette_guess(challenge_id: int, guess: str) -> tuple[bool, dict]:
    """(bonne réponse ?, réponse complète) — sans rien enregistrer."""
    answer = _get_answer_for_challenge(challenge_id)
    return matches_answer(guess.strip().lower(), answer["character_name"].strip().lower()), answer


def submit_trivia(user_id: int, challenge_id: int, challenge_date: date_type, answers: list[int]) -> dict:
    graded = grade_trivia(get_challenge_for_date(challenge_date), answers)
    score, correct_count, solved = graded["score"], graded["correct_count"], graded["solved"]
    reward = TRIVIA_REWARD if solved else 0

    with pool.connection() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    SELECT fn_submit_trivia_attempt(
                        %s::integer, %s::integer, %s::date, %s::jsonb, %s::integer, %s::boolean, %s::integer
                    )
                    """,
                    (user_id, challenge_id, challenge_date, Json(answers), score, solved, reward),
                )
            except Exception as e:
                conn.rollback()
                raise ValueError(str(e)) from e
        conn.commit()

    return {"result": "solved" if solved else "failed", "score": score, "correct_count": correct_count}


def submit_silhouette_guess(user_id: int, challenge_id: int, challenge_date: date_type, guess: str) -> dict:
    answer = _get_answer_for_challenge(challenge_id)
    correct_name = answer["character_name"]

    guess_correct = matches_answer(guess.strip().lower(), correct_name.strip().lower())

    with pool.connection() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    SELECT * FROM fn_submit_silhouette_guess(
                        %s::integer, %s::integer, %s::date, %s::text, %s::boolean, %s::integer, %s::integer
                    )
                    """,
                    (user_id, challenge_id, challenge_date, guess, guess_correct,
                     MAX_SILHOUETTE_GUESSES, SILHOUETTE_REWARD),
                )
                row = cur.fetchone()
            except Exception as e:
                conn.rollback()
                raise ValueError(str(e)) from e
        conn.commit()

    return {"result": row["result"], "guesses_used": row["guesses_used"], "guess_correct": guess_correct}


def get_streak(user_id: int) -> Streak:
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM streaks WHERE user_id = %s", (user_id,))
            row = cur.fetchone()
    return Streak(**row) if row else Streak()

def list_all_challenges() -> list[dict]:
    """Vue admin — contient answer, contrairement à get_challenge_for_date."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM daily_challenges ORDER BY challenge_date DESC")
            return cur.fetchall()


def delete_challenge(challenge_id: int) -> None:
    """Échoue avec une erreur FK claire si des tentatives existent déjà
    dessus — volontaire, pas de cascade pour ne jamais effacer la partie
    d'un joueur silencieusement."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute("DELETE FROM daily_challenges WHERE id = %s", (challenge_id,))
            except Exception as e:
                conn.rollback()
                raise ValueError("Can't delete — this challenge already has player attempts on it") from e
        conn.commit()