import chess
import chess.engine
import sqlite3
from tqdm import tqdm


# Constants
DEPTH = 60
TIME_LIMIT = 5

games_conn = sqlite3.connect('games_analysis.db')
games_cursor = games_conn.cursor()

engine = chess.engine.SimpleEngine.popen_uci('../stockfish/stockfish-ubuntu-x86-64-avx2')
engine.configure({"Threads": 12, "Hash": 8192})


games_cursor.execute('''
    CREATE TABLE IF NOT EXISTS mate_positions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_url TEXT,
        fen TEXT UNIQUE,
        best_move TEXT,
        depth INTEGER,
        hard INTEGER,
        n INTEGER
    )
''')

games_cursor.execute(f'''
    SELECT DISTINCT p.fen, g.url
    FROM positions p
    INNER JOIN games g
        ON p.game_id = g.game_id
    WHERE p.evaluation LIKE 'mate %'
        AND NOT EXISTS (SELECT 1 FROM mate_positions mp WHERE mp.fen = p.fen)
        AND DEPTH = 20
    ORDER BY RANDOM();
''')

for index, (fen, url) in enumerate(tqdm(games_cursor.fetchall())):
    board = chess.Board(fen)
    analysis = engine.analyse(board, chess.engine.Limit(depth=DEPTH, time=TIME_LIMIT))
    score = analysis['score'].pov(board.turn)
    mate_value = score.mate()

    analysis_d10 = engine.analyse(board, chess.engine.Limit(depth=10))
    mate_value_d10 = analysis['score'].pov(board.turn).mate()

    # Skip if it's mate against the current player, or not mate, or unsolvable
    if mate_value is None or mate_value < 0 or analysis.get('pv') is None:
        games_cursor.execute(f'''
            UPDATE positions
            SET evaluation = "{f"cp {score.score()}"}", depth = {analysis.get('depth')}
            WHERE fen = "{fen}";
        ''')
        continue

    best_move = board.san(analysis.get('pv')[0])
    games_cursor.execute(f'''
        INSERT OR IGNORE INTO mate_positions(game_url, fen, best_move, depth, n)
        VALUES ("{url}", "{fen}", "{best_move}", {analysis.get('depth')}, {mate_value})
    ''')

    games_conn.commit()

games_conn.close()