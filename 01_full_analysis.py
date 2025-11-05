#!/usr/bin/env python3
import argparse
import datetime
import hashlib
import os
import sqlite3
import sys
import time
from typing import Dict

import chess
import chess.engine
import chess.pgn
import requests
from tqdm import tqdm

# URL to download PGN data if it doesn't already exist.
PGN_DOWNLOAD_URL = "https://lichess.org/api/games/user/zackattack614?tags=true&clocks=true&evals=false&opening=false&literate=false"

def download_pgn(pgn_url: str, pgn_path: str) -> None:
    """Download PGN data from the given URL if the file doesn't exist."""
    print(f"Downloading PGN data from {pgn_url}...")
    try:
        response = requests.get(pgn_url, stream=True)
        response.raise_for_status()
    except Exception as e:
        print(f"Error downloading PGN data: {e}")
        sys.exit(1)
    with open(pgn_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=8192):
            if chunk:
                f.write(chunk)
    print(f"Downloaded PGN data saved to {pgn_path}.")

def create_tables(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS games (
                game_id TEXT PRIMARY KEY,
                white TEXT,
                black TEXT,
                white_elo INTEGER,
                black_elo INTEGER,
                time_control TEXT,
                result TEXT,
                url TEXT,
                variant TEXT,
                date TEXT,
                eco TEXT,
                raw_pgn TEXT
            );
            """
        )
        # Positions table includes extra columns for engine analysis.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS positions (
                game_id TEXT,
                fen TEXT,
                half_move_number INTEGER,
                played_move TEXT,
                evaluation TEXT,
                version TEXT,
                depth INTEGER,
                best_move TEXT,
                PRIMARY KEY (game_id, fen),
                FOREIGN KEY (game_id) REFERENCES games(game_id)
            );
            """
        )
        # Table to store puzzles.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS puzzles (
                fen TEXT,
                game_id TEXT
            );
            """
        )

def process_game(game: chess.pgn.Game, conn: sqlite3.Connection, stats: Dict[str, float]) -> None:
    headers = game.headers
    # Export PGN (including headers) to compute a hash.
    pgn_str = game.accept(chess.pgn.StringExporter(headers=True, variations=False, comments=False))
    pgn_hash = hashlib.sha1(pgn_str.encode("utf-8")).hexdigest()

    # Fix time control formatting.
    time_control = headers.get("TimeControl", "")
    if '?' in time_control:
        time_control = '1000000'
    if "+" not in time_control:
        time_control += "+0"

    site = headers.get("Site", "")
    if site.lower() == "chess.com":
        site = "https://www.lichess.org"

    game_id = headers.get("GameId", pgn_hash)

    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO games 
            (game_id, white, black, white_elo, black_elo, time_control, result, url, variant, date, eco, raw_pgn)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                game_id,
                headers.get("White", ""),
                headers.get("Black", ""),
                int(headers.get("WhiteElo", "0") if headers.get("WhiteElo", "0") != "?" else 1500),
                int(headers.get("BlackElo", "0") if headers.get("BlackElo", "0") != "?" else 1500),
                time_control,
                headers.get("Result", ""),
                site,
                headers.get("Variant", "Standard"),
                headers.get("Date", ""),
                headers.get("ECO", ""),
                pgn_str,
            ),
        )

    # Skip processing if positions already exist for this game.
    cursor = conn.execute("SELECT COUNT(*) FROM positions WHERE game_id = ?", (game_id,))
    if cursor.fetchone()[0] > 0:
        return

    board = game.board()
    half_move_number = 0
    for move in game.mainline_moves():
        pre_move_board = board.copy()
        try:
            played_move_san = pre_move_board.san(move)
        except Exception:
            board.push(move)
            continue

        board.push(move)
        half_move_number += 1
        fen = board.fen()

        with conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO positions 
                (game_id, fen, half_move_number, played_move)
                VALUES (?, ?, ?, ?)
                """,
                (game_id, fen, half_move_number, played_move_san),
            )

        stats["positions_processed"] += 1
        current_time = time.time()
        if current_time - stats["last_update_time"] >= 1:
            total_elapsed = current_time - stats["start_time"]
            speed = stats["positions_processed"] / total_elapsed if total_elapsed else 0
            print(
                f"Positions processed: {stats['positions_processed']} ({speed:.2f} positions/sec)",
                end="\r",
                flush=True,
            )
            stats["last_update_time"] = current_time

def load_pgn_into_db(pgn_path: str, conn: sqlite3.Connection) -> None:
    stats: Dict[str, float] = {
        "positions_processed": 0,
        "start_time": time.time(),
        "last_update_time": time.time(),
    }
    with open(pgn_path, "r", encoding="utf-8") as pgn_file:
        while True:
            game = chess.pgn.read_game(pgn_file)
            if game is None:
                break
            headers = game.headers
            # Skip games involving lichess AI.
            if "lichess AI" in headers.get("Black", "") or "lichess AI" in headers.get("White", ""):
                continue
            process_game(game, conn, stats)
    total_elapsed = time.time() - stats["start_time"]
    speed = stats["positions_processed"] / total_elapsed if total_elapsed else 0
    print(
        f"\nFinished processing {stats['positions_processed']} positions in {total_elapsed:.2f} seconds ({speed:.2f} positions/sec)"
    )

def analyze_positions(conn: sqlite3.Connection, engine_path: str) -> None:
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    try:
        engine = chess.engine.SimpleEngine.popen_uci(engine_path)
    except Exception as e:
        print(f"Error launching engine: {e}")
        sys.exit(1)
    engine_opts = {"Threads": 12, "Hash": 8192}
    engine.configure(engine_opts)

    total = conn.execute(
        "SELECT COUNT(DISTINCT fen) FROM positions p INNER JOIN games g ON g.game_id = p.game_id WHERE g.variant = 'Standard' AND evaluation IS NULL"
    ).fetchone()[0]
    start_time = time.time()
    batch_size = 100
    with tqdm(total=total, desc="Processing positions", file=sys.stdout) as pbar:
        while True:
            cursor.execute(
                """
                SELECT DISTINCT fen, positions.game_id
                FROM positions
                INNER JOIN games g ON positions.game_id = g.game_id
                WHERE positions.evaluation IS NULL AND g.variant = 'Standard'
                ORDER BY positions.game_id DESC
                LIMIT ?
                """,
                (batch_size,),
            )
            results = cursor.fetchall()
            if not results:
                break

            for row in results:
                fen = row["fen"]
                game_id = row["game_id"]
                board = chess.Board(fen)
                try:
                    analysis_d20 = engine.analyse(board, chess.engine.Limit(depth=20))
                    analysis_d6 = engine.analyse(board, chess.engine.Limit(depth=6))
                except Exception:
                    continue

                d20_score = analysis_d20['score'].pov(board.turn)
                d6_score = analysis_d6['score'].pov(board.turn)
                best_move_obj = analysis_d20.get("pv", [None])[0]
                try:
                    best_move_san = board.san(best_move_obj) if best_move_obj else ""
                except Exception:
                    best_move_san = ""
                if d20_score.is_mate():
                    evaluation_str = f"mate {d20_score.mate()}"
                else:
                    evaluation_str = f"cp {d20_score.score()}"

                cursor.execute(
                    """
                    UPDATE positions
                    SET evaluation = ?, version = "17", depth = 20, best_move = ?
                    WHERE fen = ?
                    """,
                    (evaluation_str, best_move_san, fen),
                )
                pbar.update(1)
                elapsed = time.time() - start_time
                if elapsed > 0 and pbar.n > 0:
                    avg_it_per_sec = pbar.n / elapsed
                    remaining = total - pbar.n
                    eta_seconds = remaining / avg_it_per_sec if avg_it_per_sec > 0 else 0
                    eta_td = datetime.timedelta(seconds=int(eta_seconds))
                    expected_completion_str = str(eta_td)
                    pbar.set_postfix(avg_it_per_sec=f"{avg_it_per_sec:.2f}", eta=expected_completion_str)

                try:
                    if not d20_score.is_mate():
                        if d20_score.score() - d6_score.score() < 300:
                            continue
                    else:
                        if (d20_score.mate() > 4) or (d20_score.mate() < 0):
                            continue
                        if d6_score.is_mate():
                            if d20_score.mate() - d6_score.mate() < 3:
                                continue
                except Exception:
                    continue

                try:
                    analysis = engine.analyse(board, chess.engine.Limit(depth=20), multipv=2)
                    second_best_score = analysis[1]["score"].pov(board.turn)
                except Exception:
                    second_best_score = d20_score

                try:
                    if d20_score.score() - second_best_score.score() < 100:
                        continue
                except Exception:
                    continue

                cursor.execute(
                    """
                    INSERT INTO puzzles(fen, game_id)
                    VALUES(?, ?)
                    """,
                    (fen, game_id),
                )
            conn.commit()
    engine.quit()

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download PGN data, load games into a SQLite3 database, and analyze positions using Stockfish."
    )
    parser.add_argument("--pgn", type=str, default="lichess_games.pgn", help="Path to the PGN file.")
    parser.add_argument("--db", type=str, default="games_analysis.db", help="Path to the SQLite3 database.")
    parser.add_argument("--stockfish", type=str, default="../stockfish/stockfish-ubuntu-x86-64-avx2",
                        help="Path to the Stockfish engine binary.")
    args = parser.parse_args()

    # Download the PGN data if the file doesn't exist.
    if not os.path.exists(args.pgn):
        download_pgn(PGN_DOWNLOAD_URL, args.pgn)

    try:
        conn = sqlite3.connect(args.db)
    except sqlite3.Error as e:
        print(f"Error connecting to database: {e}")
        sys.exit(1)

    create_tables(conn)
    load_pgn_into_db(args.pgn, conn)
    analyze_positions(conn, args.stockfish)
    conn.close()

if __name__ == "__main__":
    main()
