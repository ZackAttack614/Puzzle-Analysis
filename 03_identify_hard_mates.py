import chess
import chess.engine
import sqlite3
from tqdm import tqdm


# Constants
DEPTH = 10

games_conn = sqlite3.connect('games_analysis.db')
games_cursor = games_conn.cursor()

engine = chess.engine.SimpleEngine.popen_uci('../stockfish/stockfish-ubuntu-x86-64-avx2')
engine.configure({"Threads": 12, "Hash": 8192})


games_cursor.execute(f'''
    SELECT fen
    FROM mate_positions
    WHERE depth > 35
    ORDER BY n asc;
''')

for index, fen in enumerate(tqdm(games_cursor.fetchall())):
    board = chess.Board(fen[0])
    analysis = engine.analyse(board, chess.engine.Limit(depth=DEPTH))
    score = analysis['score'].pov(board.turn)
    mate_value = score.mate()

    if mate_value is None:
        games_cursor.execute(f'''
            UPDATE mate_positions
            SET hard = 1
            WHERE fen = "{fen[0]}";
        ''')

    games_conn.commit()

games_conn.close()