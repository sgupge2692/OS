"""テンプレートベースの Web App Generator。

自然言語の仕様から、ローカルで起動できるフルスタック TODO / 筋トレ管理アプリを生成する。
生成物は呼び出し側が指定したワークスペースに閉じる。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

TODO_KEYWORDS = ("todo", "to-do", "タスク", "やること", "todoアプリ", "todolist")
FITNESS_KEYWORDS = ("筋トレ", "fitness", "workout", "トレーニング", "筋力")


class WebAppError(Exception):
    """生成条件の検証失敗。"""


@dataclass
class WebAppResult:
    kind: str
    title: str
    workspace: str
    spec: str
    files: list[str] = field(default_factory=list)
    screen_plan: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "title": self.title,
            "workspace": self.workspace,
            "spec": self.spec,
            "files": list(self.files),
            "screen_plan": dict(self.screen_plan),
        }


TEMPLATES: dict[str, str] = {
    ".gitignore": """node_modules/
dist/
.venv/
__pycache__/
*.pyc
backend/data/
.env
""",
    "README.md": """# __TITLE__

__DESCRIPTION__

## 画面構成

__SCREEN_PLAN__

## 構成

- `backend/`: FastAPI + SQLite（stdlib sqlite3）
- `frontend/`: React + Vite + TypeScript
- `compose.yaml`: backend / frontend のローカル起動（127.0.0.1 のみ公開）

## 起動（Docker Compose）

```bash
docker compose up --build
```

- 画面: http://localhost:5173
- API: http://localhost:8000/api/health
- ヘルスチェック: http://localhost:8000/healthz
- API ドキュメント: http://localhost:8000/docs

## 起動（ローカル）

### backend

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload --port 8000
```

### frontend

```bash
cd frontend
npm install
npm run dev
```

画面は http://localhost:5173。Vite が `/api` を `http://127.0.0.1:8000` に転送する。

## テスト

```bash
cd backend
.venv/bin/python -m pytest

cd ../frontend
npm test
npm run build
```

## API

| Method | Path | 内容 |
|---|---|---|
| GET | `/api/health` | ヘルスチェック |
| GET | `/healthz` | ヘルスチェック（死活監視用） |
| GET | `/api/todos` | 一覧 |
| POST | `/api/todos` | 追加 |
| PATCH | `/api/todos/{id}` | 更新 |
| DELETE | `/api/todos/{id}` | 削除 |

## データ

SQLite は `backend/data/todos.db`（Compose では `/data/todos.db`）。
`TODO_DB_PATH` で変更できる。

## 注意

- 秘密情報は含まない。`.env` は生成しない。
- 本番向けの認証・権限・マイグレーションは未実装。
- 生成物は RyotaOS 本体とは独立しており、commit / push は行わない。
""",
    "compose.yaml": """services:
  backend:
    build: ./backend
    ports:
      - "127.0.0.1:8000:8000"
    environment:
      TODO_DB_PATH: /data/todos.db
    volumes:
      - ./backend/data:/data

  frontend:
    build: ./frontend
    ports:
      - "127.0.0.1:5173:5173"
    environment:
      VITE_API_PROXY_TARGET: http://backend:8000
    depends_on:
      - backend
""",
    "backend/.dockerignore": """.venv/
__pycache__/
data/
tests/
""",
    "frontend/.dockerignore": """node_modules/
dist/
""",
    "backend/requirements.txt": """fastapi>=0.115,<1
uvicorn[standard]>=0.32,<1
""",
    "backend/requirements-dev.txt": """-r requirements.txt
pytest>=8,<9
httpx>=0.28,<1
""",
    "backend/Dockerfile": """FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN mkdir -p /data
ENV TODO_DB_PATH=/data/todos.db
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
""",
    "backend/app/__init__.py": '"""__TITLE__ backend."""\n',
    "backend/app/db.py": '''from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "todos.db"


def database_path() -> Path:
    return Path(os.environ.get("TODO_DB_PATH", str(DEFAULT_DB_PATH)))


def connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with connect() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS todos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
''',
    "backend/app/schemas.py": """from __future__ import annotations

from pydantic import BaseModel, Field


class Todo(BaseModel):
    id: int
    title: str
    completed: bool
    created_at: str
    updated_at: str


class TodoCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class TodoUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    completed: bool | None = None
""",
    "backend/app/main.py": '''from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware

from .db import connect, init_db
from .schemas import Todo, TodoCreate, TodoUpdate


def _cors_origins() -> list[str]:
    raw = os.environ.get(
        "TODO_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    )
    return [item.strip() for item in raw.split(",") if item.strip()]


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="__TITLE__ API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


def _row_to_todo(row) -> Todo:
    return Todo(
        id=int(row["id"]),
        title=str(row["title"]),
        completed=bool(row["completed"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _fetch(connection, todo_id: int):
    return connection.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "app": "__SLUG__"}


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/api/todos", response_model=list[Todo])
def list_todos() -> list[Todo]:
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM todos ORDER BY completed ASC, id DESC"
        ).fetchall()
    return [_row_to_todo(row) for row in rows]


@app.post("/api/todos", response_model=Todo, status_code=status.HTTP_201_CREATED)
def create_todo(payload: TodoCreate) -> Todo:
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    with connect() as connection:
        cursor = connection.execute(
            "INSERT INTO todos (title) VALUES (?)", (title,)
        )
        row = _fetch(connection, int(cursor.lastrowid))
    return _row_to_todo(row)


@app.patch("/api/todos/{todo_id}", response_model=Todo)
def update_todo(todo_id: int, payload: TodoUpdate) -> Todo:
    updates: list[str] = []
    params: list[object] = []
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="title is required")
        updates.append("title = ?")
        params.append(title)
    if payload.completed is not None:
        updates.append("completed = ?")
        params.append(1 if payload.completed else 0)
    if not updates:
        raise HTTPException(status_code=400, detail="no fields to update")
    updates.append("updated_at = datetime('now')")
    params.append(todo_id)
    with connect() as connection:
        connection.execute(
            f"UPDATE todos SET {', '.join(updates)} WHERE id = ?", params
        )
        row = _fetch(connection, todo_id)
    if row is None:
        raise HTTPException(status_code=404, detail="todo not found")
    return _row_to_todo(row)


@app.delete("/api/todos/{todo_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_todo(todo_id: int) -> None:
    with connect() as connection:
        row = _fetch(connection, todo_id)
        if row is None:
            raise HTTPException(status_code=404, detail="todo not found")
        connection.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
''',
    "backend/tests/test_api.py": """from __future__ import annotations

import os
import tempfile

os.environ["TODO_DB_PATH"] = str(
    tempfile.mkdtemp(prefix="todo-test-") + "/todos.db"
)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def test_healthz():
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


def test_crud_flow():
    with TestClient(app) as client:
        created = client.post("/api/todos", json={"title": "first task"})
        assert created.status_code == 201
        todo = created.json()
        assert todo["title"] == "first task"
        assert todo["completed"] is False

        listed = client.get("/api/todos")
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()] == [todo["id"]]

        updated = client.patch(
            f"/api/todos/{todo['id']}", json={"completed": True, "title": "done"}
        )
        assert updated.status_code == 200
        assert updated.json()["completed"] is True
        assert updated.json()["title"] == "done"

        deleted = client.delete(f"/api/todos/{todo['id']}")
        assert deleted.status_code == 204
        assert client.get("/api/todos").json() == []


def test_validation_and_not_found():
    with TestClient(app) as client:
        assert client.post("/api/todos", json={"title": ""}).status_code == 422
        assert client.post("/api/todos", json={"title": "   "}).status_code == 400
        assert client.patch("/api/todos/9999", json={"completed": True}).status_code == 404
        assert client.delete("/api/todos/9999").status_code == 404
""",
    "frontend/package.json": """{
  "name": "__SLUG__-frontend",
  "private": true,
  "version": "0.1.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "tsc --noEmit && vite build",
    "preview": "vite preview",
    "test": "vitest run"
  },
  "dependencies": {
    "react": "^19.0.0",
    "react-dom": "^19.0.0"
  },
  "devDependencies": {
    "@types/react": "^19.0.0",
    "@types/react-dom": "^19.0.0",
    "@vitejs/plugin-react": "^4.3.4",
    "typescript": "~5.7.2",
    "vite": "^6.0.5",
    "vitest": "^2.1.8"
  }
}
""",
    "frontend/Dockerfile": """FROM node:22-alpine

WORKDIR /app
COPY package.json ./
RUN npm install
COPY . .
EXPOSE 5173
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
""",
    "frontend/tsconfig.json": """{
  "compilerOptions": {
    "target": "ES2022",
    "useDefineForClassFields": true,
    "lib": ["ES2022", "DOM", "DOM.Iterable"],
    "module": "ESNext",
    "skipLibCheck": true,
    "moduleResolution": "bundler",
    "allowImportingTsExtensions": true,
    "resolveJsonModule": true,
    "isolatedModules": true,
    "noEmit": true,
    "jsx": "react-jsx",
    "strict": true,
    "noUnusedLocals": true,
    "noUnusedParameters": true,
    "noFallthroughCasesInSwitch": true
  },
  "include": ["src"]
}
""",
    "frontend/vite.config.ts": """import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        "/api": {
          target: env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8000",
          changeOrigin: true,
        },
      },
    },
  };
});
""",
    "frontend/index.html": """<!doctype html>
<html lang="ja">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>__TITLE__</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
""",
    "frontend/src/main.tsx": """import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>
);
""",
    "frontend/src/types.ts": """export type Todo = {
  id: number;
  title: string;
  completed: boolean;
  created_at: string;
  updated_at: string;
};

export type Filter = "all" | "active" | "done";
""",
    "frontend/src/filter.ts": """import type { Filter, Todo } from "./types";

export function filterTodos(todos: Todo[], filter: Filter): Todo[] {
  if (filter === "active") return todos.filter((todo) => !todo.completed);
  if (filter === "done") return todos.filter((todo) => todo.completed);
  return todos;
}
""",
    "frontend/src/filter.test.ts": """import { describe, expect, it } from "vitest";
import { filterTodos } from "./filter";
import type { Todo } from "./types";

function todo(id: number, completed: boolean): Todo {
  return {
    id,
    title: `task ${id}`,
    completed,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

describe("filterTodos", () => {
  const todos = [todo(1, false), todo(2, true), todo(3, false)];

  it("returns all todos by default", () => {
    expect(filterTodos(todos, "all")).toHaveLength(3);
  });

  it("filters active todos", () => {
    expect(filterTodos(todos, "active").map((item) => item.id)).toEqual([1, 3]);
  });

  it("filters done todos", () => {
    expect(filterTodos(todos, "done").map((item) => item.id)).toEqual([2]);
  });
});
""",
    "frontend/src/api.ts": """import type { Todo } from "./types";

const BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail || `HTTP ${response.status}`);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export function fetchTodos(): Promise<Todo[]> {
  return request<Todo[]>("/todos");
}

export function addTodo(title: string): Promise<Todo> {
  return request<Todo>("/todos", {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

export function updateTodo(
  id: number,
  patch: Partial<Pick<Todo, "title" | "completed">>
): Promise<Todo> {
  return request<Todo>(`/todos/${id}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

export function deleteTodo(id: number): Promise<void> {
  return request<void>(`/todos/${id}`, { method: "DELETE" });
}
""",
    "frontend/src/App.tsx": """import { useEffect, useMemo, useState, type FormEvent } from "react";
import { addTodo, deleteTodo, fetchTodos, updateTodo } from "./api";
import { filterTodos } from "./filter";
import type { Filter, Todo } from "./types";

export default function App() {
  const [todos, setTodos] = useState<Todo[]>([]);
  const [title, setTitle] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setTodos(await fetchTodos());
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "読み込みに失敗しました");
    }
  }

  useEffect(() => {
    void load();
  }, []);

  const visible = useMemo(() => filterTodos(todos, filter), [filter, todos]);

  const remaining = todos.filter((todo) => !todo.completed).length;

  async function submit(event: FormEvent) {
    event.preventDefault();
    const value = title.trim();
    if (!value || busy) return;
    setBusy(true);
    try {
      const created = await addTodo(value);
      setTodos((current) => [created, ...current]);
      setTitle("");
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "追加に失敗しました");
    } finally {
      setBusy(false);
    }
  }

  async function toggle(todo: Todo) {
    try {
      const updated = await updateTodo(todo.id, { completed: !todo.completed });
      setTodos((current) => current.map((item) => (item.id === updated.id ? updated : item)));
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "更新に失敗しました");
    }
  }

  async function remove(todo: Todo) {
    try {
      await deleteTodo(todo.id);
      setTodos((current) => current.filter((item) => item.id !== todo.id));
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "削除に失敗しました");
    }
  }

  return (
    <main className="app">
      <header>
        <h1>__TITLE__</h1>
        <p className="subtitle">残り {remaining} 件 / 全 {todos.length} 件</p>
      </header>

      <form className="add-form" onSubmit={submit}>
        <input
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          placeholder="新しいタスク"
          maxLength={200}
          aria-label="新しいタスク"
        />
        <button type="submit" disabled={busy || !title.trim()}>
          追加
        </button>
      </form>

      <nav className="filters" aria-label="フィルタ">
        {(["all", "active", "done"] as Filter[]).map((value) => (
          <button
            key={value}
            type="button"
            className={filter === value ? "active" : ""}
            onClick={() => setFilter(value)}
          >
            {value === "all" ? "すべて" : value === "active" ? "未完了" : "完了"}
          </button>
        ))}
      </nav>

      {error ? <p className="error" role="alert">{error}</p> : null}

      <ul className="todo-list">
        {visible.map((todo) => (
          <li key={todo.id} className={todo.completed ? "completed" : ""}>
            <label>
              <input
                type="checkbox"
                checked={todo.completed}
                onChange={() => void toggle(todo)}
              />
              <span>{todo.title}</span>
            </label>
            <button
              type="button"
              className="delete"
              onClick={() => void remove(todo)}
              aria-label={`${todo.title} を削除`}
            >
              削除
            </button>
          </li>
        ))}
      </ul>

      {visible.length === 0 ? <p className="empty">タスクはありません。</p> : null}
    </main>
  );
}
""",
    "frontend/src/styles.css": """:root {
  color-scheme: light dark;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: #0f172a;
  color: #e2e8f0;
}

* {
  box-sizing: border-box;
}

body {
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: start center;
  padding: 48px 16px;
  background: radial-gradient(circle at top, #1e293b, #0f172a 60%);
}

.app {
  width: min(640px, 100%);
  background: rgba(15, 23, 42, 0.92);
  border: 1px solid #334155;
  border-radius: 16px;
  padding: 28px;
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
}

h1 {
  margin: 0 0 4px;
  font-size: 1.8rem;
}

.subtitle {
  margin: 0 0 20px;
  color: #94a3b8;
}

.add-form {
  display: flex;
  gap: 8px;
}

.add-form input {
  flex: 1;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid #475569;
  background: #020617;
  color: inherit;
  font-size: 1rem;
}

button {
  border: 0;
  border-radius: 10px;
  padding: 10px 14px;
  background: #38bdf8;
  color: #082f49;
  font-weight: 700;
  cursor: pointer;
}

button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.filters {
  display: flex;
  gap: 8px;
  margin: 18px 0;
}

.filters button {
  background: #1e293b;
  color: #cbd5e1;
  font-weight: 500;
}

.filters button.active {
  background: #38bdf8;
  color: #082f49;
}

.todo-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.todo-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-radius: 10px;
  background: #111c33;
  border: 1px solid #263449;
}

.todo-list li label {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 1;
  cursor: pointer;
}

.todo-list li.completed span {
  text-decoration: line-through;
  color: #64748b;
}

.todo-list .delete {
  background: transparent;
  color: #f87171;
  padding: 6px 8px;
}

.error {
  color: #fca5a5;
  background: rgba(127, 29, 29, 0.35);
  border: 1px solid #7f1d1d;
  padding: 10px 12px;
  border-radius: 10px;
}

.empty {
  color: #94a3b8;
  text-align: center;
  padding: 18px 0 4px;
}
""",
}


FITNESS_TEMPLATES: dict[str, str] = {
    ".gitignore": """node_modules/
dist/
.venv/
__pycache__/
*.pyc
backend/data/
.env
""",
    "README.md": """# __TITLE__

__DESCRIPTION__

## 要件から生成した画面構成

__SCREEN_PLAN__

## 主な機能

- 複数ページ（記録 / 履歴 / 分析）の画面構成とナビゲーション
- 種目・重量・セット・回数・日付・メモの登録、編集、削除（CRUD）
- フロントエンドとバックエンド双方のフォームバリデーション
- 履歴の検索・編集・削除
- 種目別の最大重量とボリュームの成長グラフ（SVG）
- FastAPI + SQLite による永続化（`FITNESS_DB_PATH` で DB パスを変更可能）
- React + TypeScript + Vite、Docker Compose（127.0.0.1 のみ公開）
- backend pytest と frontend Vitest のテストを生成

## 構成

- `backend/`: FastAPI + SQLite（stdlib sqlite3）
- `frontend/`: React + Vite + TypeScript（複数ページ、SVG 成長グラフ）
- `compose.yaml`: backend / frontend のローカル起動（127.0.0.1 のみ公開）
- `reviews/`: `code e2e` 実行時に保存される Multi-Agent レビュー（任意）

## 起動（Docker Compose）

```bash
docker compose up --build
```

- 画面: http://localhost:5173
- API: http://localhost:8000/api/health
- ヘルスチェック: http://localhost:8000/healthz
- API ドキュメント: http://localhost:8000/docs

## 起動（ローカル）

### backend

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload --port 8000
```

### frontend

```bash
cd frontend
npm install
npm run dev
```

画面は http://localhost:5173。Vite が `/api` を `http://127.0.0.1:8000` に転送する。

### ローカル起動確認

1. backend を起動し `curl http://127.0.0.1:8000/healthz` が `{"status":"ok"}` を返すことを確認する
2. frontend を起動し http://127.0.0.1:5173 が表示されることを確認する
3. 記録ページから種目・重量・セット・回数を登録し、履歴ページで編集・削除、分析ページで成長グラフを確認する

## テスト

```bash
cd backend
.venv/bin/python -m pytest

cd ../frontend
npm test
npm run build
```

`code e2e --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"` は生成後に
Coding Agent でバックエンドのテスト失敗を最大2回まで安全に自動修正し、
backend/frontend テスト・ビルド・ローカル起動・Docker Compose を順に検証する。

## API

| Method | Path | 内容 |
|---|---|---|
| GET | `/api/health` | ヘルスチェック |
| GET | `/healthz` | ヘルスチェック（死活監視用） |
| GET | `/api/workouts` | 記録一覧（日付降順） |
| POST | `/api/workouts` | 記録の追加 |
| PATCH | `/api/workouts/{id}` | 記録の更新 |
| DELETE | `/api/workouts/{id}` | 記録の削除 |
| GET | `/api/workouts/progress` | 種目・日付別の最大重量とボリューム（成長グラフ用） |

### フォームバリデーション

- 種目: 必須、1〜100文字、空白のみ不可
- 重量: 0〜1000kg
- セット: 1〜100の整数
- 回数: 1〜1000の整数
- 日付: `YYYY-MM-DD`
- メモ: 2000文字以内

## データ

SQLite は `backend/data/fitness.db`（Compose では `/data/fitness.db`）。
`FITNESS_DB_PATH` で変更できる。JSON API は `exercise` / `weight_kg` / `sets` /
`reps` / `performed_on` / `notes` を扱う。

## 注意

- 秘密情報は含まない。`.env` は生成しない。
- 本番向けの認証・権限・マイグレーションは未実装。
- 生成物は RyotaOS 本体とは独立しており、commit / push は行わない。
""",
    "compose.yaml": """services:
  backend:
    build: ./backend
    ports:
      - "127.0.0.1:8000:8000"
    environment:
      FITNESS_DB_PATH: /data/fitness.db
    volumes:
      - ./backend/data:/data

  frontend:
    build: ./frontend
    ports:
      - "127.0.0.1:5173:5173"
    environment:
      VITE_API_PROXY_TARGET: http://backend:8000
    depends_on:
      - backend
""",
    "backend/.dockerignore": """.venv/
__pycache__/
data/
tests/
""",
    "frontend/.dockerignore": """node_modules/
dist/
""",
    "backend/requirements.txt": """fastapi>=0.115,<1
uvicorn[standard]>=0.32,<1
""",
    "backend/requirements-dev.txt": """-r requirements.txt
pytest>=8,<9
httpx>=0.28,<1
""",
    "backend/Dockerfile": """FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN mkdir -p /data
ENV FITNESS_DB_PATH=/data/fitness.db
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
""",
    "backend/app/__init__.py": '"""__TITLE__ backend."""\n',
    "backend/app/db.py": '''from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "fitness.db"


def database_path() -> Path:
    return Path(os.environ.get("FITNESS_DB_PATH", str(DEFAULT_DB_PATH)))


def connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with connect() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS workouts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exercise TEXT NOT NULL,
                weight_kg REAL NOT NULL DEFAULT 0,
                sets INTEGER NOT NULL,
                reps INTEGER NOT NULL,
                performed_on TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
''',
    "backend/app/schemas.py": """from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field, field_validator


class Workout(BaseModel):
    id: int
    exercise: str
    weight_kg: float
    sets: int
    reps: int
    performed_on: str
    notes: str
    created_at: str
    updated_at: str


class WorkoutCreate(BaseModel):
    exercise: str = Field(min_length=1, max_length=100)
    weight_kg: float = Field(default=0, ge=0, le=1000)
    sets: int = Field(ge=1, le=100)
    reps: int = Field(ge=1, le=1000)
    performed_on: str = Field(default="", max_length=10)
    notes: str = Field(default="", max_length=2000)

    @field_validator("performed_on")
    @classmethod
    def normalize_date(cls, value: str) -> str:
        raw = value.strip()
        if not raw:
            return date.today().isoformat()
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError as exc:
            raise ValueError("performed_on must be YYYY-MM-DD") from exc


class WorkoutUpdate(BaseModel):
    exercise: str | None = Field(default=None, min_length=1, max_length=100)
    weight_kg: float | None = Field(default=None, ge=0, le=1000)
    sets: int | None = Field(default=None, ge=1, le=100)
    reps: int | None = Field(default=None, ge=1, le=1000)
    performed_on: str | None = Field(default=None, max_length=10)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("performed_on")
    @classmethod
    def normalize_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        raw = value.strip()
        if not raw:
            raise ValueError("performed_on must be YYYY-MM-DD")
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError as exc:
            raise ValueError("performed_on must be YYYY-MM-DD") from exc
""",
    "backend/app/main.py": '''from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware

from .db import connect, init_db
from .schemas import Workout, WorkoutCreate, WorkoutUpdate


def _cors_origins() -> list[str]:
    raw = os.environ.get(
        "FITNESS_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    )
    return [item.strip() for item in raw.split(",") if item.strip()]


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="__TITLE__ API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


def _row_to_workout(row) -> Workout:
    return Workout(
        id=int(row["id"]),
        exercise=str(row["exercise"]),
        weight_kg=float(row["weight_kg"]),
        sets=int(row["sets"]),
        reps=int(row["reps"]),
        performed_on=str(row["performed_on"]),
        notes=str(row["notes"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _fetch(connection, workout_id: int):
    return connection.execute(
        "SELECT * FROM workouts WHERE id = ?", (workout_id,)
    ).fetchone()


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "app": "__SLUG__"}


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/api/workouts", response_model=list[Workout])
def list_workouts() -> list[Workout]:
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM workouts ORDER BY performed_on DESC, id DESC"
        ).fetchall()
    return [_row_to_workout(row) for row in rows]


@app.get("/api/workouts/progress")
def workout_progress() -> list[dict]:
    with connect() as connection:
        rows = connection.execute(
            "SELECT exercise, performed_on, MAX(weight_kg) AS max_weight_kg, "
            "SUM(weight_kg * sets * reps) AS volume "
            "FROM workouts GROUP BY exercise, performed_on "
            "ORDER BY performed_on ASC, exercise ASC"
        ).fetchall()
    return [
        {
            "exercise": str(row["exercise"]),
            "performed_on": str(row["performed_on"]),
            "max_weight_kg": float(row["max_weight_kg"]),
            "volume": float(row["volume"]),
        }
        for row in rows
    ]


@app.post("/api/workouts", response_model=Workout, status_code=status.HTTP_201_CREATED)
def create_workout(payload: WorkoutCreate) -> Workout:
    exercise = payload.exercise.strip()
    if not exercise:
        raise HTTPException(status_code=400, detail="exercise is required")
    notes = payload.notes.strip()
    with connect() as connection:
        cursor = connection.execute(
            """
            INSERT INTO workouts (exercise, weight_kg, sets, reps, performed_on, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                exercise,
                payload.weight_kg,
                payload.sets,
                payload.reps,
                payload.performed_on,
                notes,
            ),
        )
        row = _fetch(connection, int(cursor.lastrowid))
    return _row_to_workout(row)


@app.patch("/api/workouts/{workout_id}", response_model=Workout)
def update_workout(workout_id: int, payload: WorkoutUpdate) -> Workout:
    updates: list[str] = []
    params: list[object] = []
    if payload.exercise is not None:
        exercise = payload.exercise.strip()
        if not exercise:
            raise HTTPException(status_code=400, detail="exercise is required")
        updates.append("exercise = ?")
        params.append(exercise)
    if payload.weight_kg is not None:
        updates.append("weight_kg = ?")
        params.append(payload.weight_kg)
    if payload.sets is not None:
        updates.append("sets = ?")
        params.append(payload.sets)
    if payload.reps is not None:
        updates.append("reps = ?")
        params.append(payload.reps)
    if payload.performed_on is not None:
        updates.append("performed_on = ?")
        params.append(payload.performed_on)
    if payload.notes is not None:
        updates.append("notes = ?")
        params.append(payload.notes.strip())
    if not updates:
        raise HTTPException(status_code=400, detail="no fields to update")
    updates.append("updated_at = datetime('now')")
    params.append(workout_id)
    with connect() as connection:
        existing = _fetch(connection, workout_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="workout not found")
        connection.execute(
            f"UPDATE workouts SET {', '.join(updates)} WHERE id = ?", params
        )
        row = _fetch(connection, workout_id)
    return _row_to_workout(row)


@app.delete("/api/workouts/{workout_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workout(workout_id: int) -> None:
    with connect() as connection:
        row = _fetch(connection, workout_id)
        if row is None:
            raise HTTPException(status_code=404, detail="workout not found")
        connection.execute("DELETE FROM workouts WHERE id = ?", (workout_id,))
''',
    "backend/tests/test_api.py": """from __future__ import annotations

import os
import tempfile

os.environ["FITNESS_DB_PATH"] = str(
    tempfile.mkdtemp(prefix="fitness-test-") + "/fitness.db"
)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def test_healthz():
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


def test_crud_flow():
    with TestClient(app) as client:
        created = client.post(
            "/api/workouts",
            json={
                "exercise": "スクワット",
                "weight_kg": 60.0,
                "sets": 3,
                "reps": 10,
                "performed_on": "2026-01-02",
                "notes": "フォーム確認",
            },
        )
        assert created.status_code == 201
        workout = created.json()
        assert workout["exercise"] == "スクワット"
        assert workout["weight_kg"] == 60.0
        assert workout["sets"] == 3
        assert workout["reps"] == 10

        listed = client.get("/api/workouts")
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()] == [workout["id"]]

        updated = client.patch(
            f"/api/workouts/{workout['id']}",
            json={"weight_kg": 65.0, "reps": 8, "notes": "重量アップ"},
        )
        assert updated.status_code == 200
        assert updated.json()["weight_kg"] == 65.0
        assert updated.json()["reps"] == 8
        assert updated.json()["notes"] == "重量アップ"

        deleted = client.delete(f"/api/workouts/{workout['id']}")
        assert deleted.status_code == 204
        assert client.get("/api/workouts").json() == []


def test_validation_and_not_found():
    with TestClient(app) as client:
        assert client.post("/api/workouts", json={"exercise": "ベンチプレス"}).status_code == 422
        assert (
            client.post(
                "/api/workouts",
                json={"exercise": "   ", "sets": 3, "reps": 10},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/workouts",
                json={"exercise": "デッドリフト", "sets": 0, "reps": 5},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/workouts",
                json={
                    "exercise": "デッドリフト",
                    "sets": 3,
                    "reps": 5,
                    "performed_on": "2026/01/02",
                },
            ).status_code
            == 422
        )
        assert client.patch("/api/workouts/9999", json={"reps": 5}).status_code == 404
        assert client.delete("/api/workouts/9999").status_code == 404


def test_progress_summary():
    with TestClient(app) as client:
        first = client.post(
            "/api/workouts",
            json={
                "exercise": "デッドリフト",
                "weight_kg": 100.0,
                "sets": 3,
                "reps": 5,
                "performed_on": "2026-01-03",
                "notes": "",
            },
        )
        assert first.status_code == 201
        second = client.post(
            "/api/workouts",
            json={
                "exercise": "デッドリフト",
                "weight_kg": 110.0,
                "sets": 2,
                "reps": 5,
                "performed_on": "2026-01-04",
                "notes": "",
            },
        )
        assert second.status_code == 201
        response = client.get("/api/workouts/progress")
        assert response.status_code == 200
        points = [
            item for item in response.json() if item["exercise"] == "デッドリフト"
        ]
        assert points == [
            {
                "exercise": "デッドリフト",
                "performed_on": "2026-01-03",
                "max_weight_kg": 100.0,
                "volume": 1500.0,
            },
            {
                "exercise": "デッドリフト",
                "performed_on": "2026-01-04",
                "max_weight_kg": 110.0,
                "volume": 1100.0,
            },
        ]
        for created in (first.json(), second.json()):
            client.delete(f"/api/workouts/{created['id']}")
""",
    "frontend/package.json": """{
  "name": "__SLUG__-frontend",
  "private": true,
  "version": "0.1.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "tsc --noEmit && vite build",
    "preview": "vite preview",
    "test": "vitest run"
  },
  "dependencies": {
    "react": "^19.0.0",
    "react-dom": "^19.0.0"
  },
  "devDependencies": {
    "@types/react": "^19.0.0",
    "@types/react-dom": "^19.0.0",
    "@vitejs/plugin-react": "^4.3.4",
    "typescript": "~5.7.2",
    "vite": "^6.0.5",
    "vitest": "^2.1.8"
  }
}
""",
    "frontend/Dockerfile": """FROM node:22-alpine

WORKDIR /app
COPY package.json ./
RUN npm install
COPY . .
EXPOSE 5173
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
""",
    "frontend/tsconfig.json": """{
  "compilerOptions": {
    "target": "ES2022",
    "useDefineForClassFields": true,
    "lib": ["ES2022", "DOM", "DOM.Iterable"],
    "module": "ESNext",
    "skipLibCheck": true,
    "moduleResolution": "bundler",
    "allowImportingTsExtensions": true,
    "resolveJsonModule": true,
    "isolatedModules": true,
    "noEmit": true,
    "jsx": "react-jsx",
    "strict": true,
    "noUnusedLocals": true,
    "noUnusedParameters": true,
    "noFallthroughCasesInSwitch": true
  },
  "include": ["src"]
}
""",
    "frontend/vite.config.ts": """import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        "/api": {
          target: env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8000",
          changeOrigin: true,
        },
      },
    },
  };
});
""",
    "frontend/index.html": """<!doctype html>
<html lang="ja">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>__TITLE__</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
""",
    "frontend/src/main.tsx": """import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>
);
""",
    "frontend/src/types.ts": """export type Workout = {
  id: number;
  exercise: string;
  weight_kg: number;
  sets: number;
  reps: number;
  performed_on: string;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type WorkoutInput = {
  exercise: string;
  weight_kg: number;
  sets: number;
  reps: number;
  performed_on: string;
  notes: string;
};

export type ProgressPoint = {
  exercise: string;
  performed_on: string;
  max_weight_kg: number;
  volume: number;
};
""",
    "frontend/src/analytics.ts": """import type { ProgressPoint, Workout } from "./types";

export function buildProgressPoints(workouts: Workout[]): ProgressPoint[] {
  const points = new Map<string, ProgressPoint>();
  for (const workout of workouts) {
    const key = `${workout.exercise}\u0000${workout.performed_on}`;
    const volume = workout.weight_kg * workout.sets * workout.reps;
    const current = points.get(key);
    if (current) {
      current.max_weight_kg = Math.max(current.max_weight_kg, workout.weight_kg);
      current.volume += volume;
    } else {
      points.set(key, {
        exercise: workout.exercise,
        performed_on: workout.performed_on,
        max_weight_kg: workout.weight_kg,
        volume,
      });
    }
  }
  return Array.from(points.values()).sort(
    (left, right) =>
      left.performed_on.localeCompare(right.performed_on) ||
      left.exercise.localeCompare(right.exercise, "ja")
  );
}

export function exerciseNames(workouts: Workout[]): string[] {
  return Array.from(new Set(workouts.map((workout) => workout.exercise))).sort(
    (left, right) => left.localeCompare(right, "ja")
  );
}

export function maxWeight(workouts: Workout[]): number {
  return workouts.reduce((max, workout) => Math.max(max, workout.weight_kg), 0);
}

export function progressForExercise(
  points: ProgressPoint[],
  exercise: string
): ProgressPoint[] {
  return points.filter((point) => point.exercise === exercise);
}
""",
    "frontend/src/analytics.test.ts": """import { describe, expect, it } from "vitest";
import {
  buildProgressPoints,
  exerciseNames,
  maxWeight,
  progressForExercise,
} from "./analytics";
import type { Workout } from "./types";

function workout(
  id: number,
  exercise: string,
  weight: number,
  sets: number,
  reps: number,
  performedOn: string
): Workout {
  return {
    id,
    exercise,
    weight_kg: weight,
    sets,
    reps,
    performed_on: performedOn,
    notes: "",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

describe("analytics", () => {
  it("groups volume and max weight by exercise and date", () => {
    const points = buildProgressPoints([
      workout(1, "スクワット", 60, 3, 10, "2026-01-02"),
      workout(2, "スクワット", 70, 2, 10, "2026-01-02"),
      workout(3, "スクワット", 80, 3, 5, "2026-01-01"),
      workout(4, "ベンチプレス", 50, 3, 8, "2026-01-02"),
    ]);
    expect(points).toEqual([
      {
        exercise: "スクワット",
        performed_on: "2026-01-01",
        max_weight_kg: 80,
        volume: 1200,
      },
      {
        exercise: "スクワット",
        performed_on: "2026-01-02",
        max_weight_kg: 70,
        volume: 3200,
      },
      {
        exercise: "ベンチプレス",
        performed_on: "2026-01-02",
        max_weight_kg: 50,
        volume: 1200,
      },
    ]);
  });

  it("extracts exercise names, max weight, and series", () => {
    const workouts = [
      workout(1, "スクワット", 60, 3, 10, "2026-01-01"),
      workout(2, "ベンチプレス", 50, 3, 8, "2026-01-02"),
      workout(3, "スクワット", 75, 3, 5, "2026-01-03"),
    ];
    expect(exerciseNames(workouts)).toEqual(["スクワット", "ベンチプレス"]);
    expect(maxWeight(workouts)).toBe(75);
    expect(maxWeight([])).toBe(0);
    const points = buildProgressPoints(workouts);
    expect(progressForExercise(points, "スクワット")).toHaveLength(2);
    expect(progressForExercise(points, "なし")).toEqual([]);
  });
});
""",
    "frontend/src/ProgressChart.tsx": """import type { ProgressPoint } from "./types";

type ProgressChartProps = {
  points: ProgressPoint[];
};

export default function ProgressChart({ points }: ProgressChartProps) {
  if (points.length === 0) {
    return <p className="empty">成長グラフを表示する記録がありません。</p>;
  }
  const width = 680;
  const height = 240;
  const padding = 36;
  const innerWidth = width - padding * 2;
  const innerHeight = height - padding * 2;
  const maxWeightValue = Math.max(...points.map((point) => point.max_weight_kg), 1);
  const maxVolumeValue = Math.max(...points.map((point) => point.volume), 1);
  const step = points.length > 1 ? innerWidth / (points.length - 1) : 0;
  const xFor = (index: number) =>
    points.length === 1 ? padding + innerWidth / 2 : padding + index * step;
  const yForWeight = (value: number) =>
    height - padding - (value / maxWeightValue) * innerHeight;
  const linePoints = points
    .map((point, index) => `${xFor(index)},${yForWeight(point.max_weight_kg)}`)
    .join(" ");
  const barWidth = Math.max(
    10,
    Math.min(44, innerWidth / Math.max(points.length, 1) - 8)
  );
  const latest = points[points.length - 1];

  return (
    <div className="chart-card">
      <svg
        className="progress-chart"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`${latest.exercise} の最大重量の成長グラフ`}
      >
        <line
          x1={padding}
          y1={height - padding}
          x2={width - padding}
          y2={height - padding}
          stroke="#334155"
        />
        <line
          x1={padding}
          y1={padding}
          x2={padding}
          y2={height - padding}
          stroke="#334155"
        />
        {points.map((point, index) => {
          const barHeight = (point.volume / maxVolumeValue) * innerHeight;
          return (
            <g key={`${point.exercise}-${point.performed_on}`}>
              <rect
                x={xFor(index) - barWidth / 2}
                y={height - padding - barHeight}
                width={barWidth}
                height={barHeight}
                rx={4}
                fill="rgba(56, 189, 248, 0.22)"
              >
                <title>
                  {point.performed_on}: {point.volume} kg ボリューム
                </title>
              </rect>
              <text
                x={xFor(index)}
                y={height - 12}
                textAnchor="middle"
                fontSize="10"
                fill="#94a3b8"
              >
                {point.performed_on.slice(5)}
              </text>
            </g>
          );
        })}
        <polyline
          points={linePoints}
          fill="none"
          stroke="#38bdf8"
          strokeWidth="3"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        {points.map((point, index) => (
          <circle
            key={`dot-${point.exercise}-${point.performed_on}`}
            cx={xFor(index)}
            cy={yForWeight(point.max_weight_kg)}
            r="4"
            fill="#38bdf8"
          >
            <title>
              {point.performed_on}: 最大 {point.max_weight_kg} kg
            </title>
          </circle>
        ))}
        <text x={padding} y={20} fontSize="11" fill="#cbd5e1">
          最大重量 (kg) / 背景バー: ボリューム
        </text>
      </svg>
      <p className="chart-note">
        最新: {latest.performed_on} / 最大 {latest.max_weight_kg} kg / ボリューム{" "}
        {Math.round(latest.volume).toLocaleString()} kg
      </p>
    </div>
  );
}
""",
    "frontend/src/volume.ts": """import type { Workout } from "./types";

export function totalVolume(workouts: Workout[]): number {
  return workouts.reduce(
    (total, workout) => total + workout.weight_kg * workout.sets * workout.reps,
    0
  );
}
""",
    "frontend/src/volume.test.ts": """import { describe, expect, it } from "vitest";
import type { Workout } from "./types";
import { totalVolume } from "./volume";

function workout(id: number, weight: number, sets: number, reps: number): Workout {
  return {
    id,
    exercise: `種目 ${id}`,
    weight_kg: weight,
    sets,
    reps,
    performed_on: "2026-01-01",
    notes: "",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

describe("totalVolume", () => {
  it("returns zero for an empty list", () => {
    expect(totalVolume([])).toBe(0);
  });

  it("sums weight times sets times reps", () => {
    expect(totalVolume([workout(1, 60, 3, 10), workout(2, 40, 5, 5)])).toBe(2800);
  });
});
""",
    "frontend/src/api.ts": """import type { Workout, WorkoutInput } from "./types";

const BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail || `HTTP ${response.status}`);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export function fetchWorkouts(): Promise<Workout[]> {
  return request<Workout[]>("/workouts");
}

export function addWorkout(input: WorkoutInput): Promise<Workout> {
  return request<Workout>("/workouts", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function updateWorkout(
  id: number,
  patch: Partial<WorkoutInput>
): Promise<Workout> {
  return request<Workout>(`/workouts/${id}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

export function deleteWorkout(id: number): Promise<void> {
  return request<void>(`/workouts/${id}`, { method: "DELETE" });
}
""",
    "frontend/src/App.tsx": """import { useEffect, useMemo, useState, type FormEvent } from "react";
import ProgressChart from "./ProgressChart";
import { addWorkout, deleteWorkout, fetchWorkouts, updateWorkout } from "./api";
import {
  buildProgressPoints,
  exerciseNames,
  maxWeight,
  progressForExercise,
} from "./analytics";
import type { Workout, WorkoutInput } from "./types";
import { totalVolume } from "./volume";

type Page = "record" | "history" | "analysis";

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

function validateInput(input: WorkoutInput): string[] {
  const errors: string[] = [];
  if (!input.exercise.trim()) {
    errors.push("種目を入力してください");
  }
  if (
    !Number.isFinite(input.weight_kg) ||
    input.weight_kg < 0 ||
    input.weight_kg > 1000
  ) {
    errors.push("重量は0〜1000kgで入力してください");
  }
  if (!Number.isInteger(input.sets) || input.sets < 1 || input.sets > 100) {
    errors.push("セットは1〜100の整数で入力してください");
  }
  if (!Number.isInteger(input.reps) || input.reps < 1 || input.reps > 1000) {
    errors.push("回数は1〜1000の整数で入力してください");
  }
  if (!/^\\d{4}-\\d{2}-\\d{2}$/.test(input.performed_on)) {
    errors.push("日付はYYYY-MM-DDで入力してください");
  }
  if (input.notes.length > 2000) {
    errors.push("メモは2000文字以内で入力してください");
  }
  return errors;
}

export default function App() {
  const [workouts, setWorkouts] = useState<Workout[]>([]);
  const [page, setPage] = useState<Page>("record");
  const [exercise, setExercise] = useState("");
  const [weightKg, setWeightKg] = useState("0");
  const [sets, setSets] = useState("3");
  const [reps, setReps] = useState("10");
  const [performedOn, setPerformedOn] = useState(today());
  const [notes, setNotes] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [validationErrors, setValidationErrors] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [selectedExercise, setSelectedExercise] = useState("");
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setWorkouts(await fetchWorkouts());
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "読み込みに失敗しました");
    }
  }

  useEffect(() => {
    void load();
  }, []);

  const volume = useMemo(() => totalVolume(workouts), [workouts]);
  const points = useMemo(() => buildProgressPoints(workouts), [workouts]);
  const exercises = useMemo(() => exerciseNames(workouts), [workouts]);
  const activeExercise = selectedExercise || exercises[0] || "";
  const chartPoints = useMemo(
    () => progressForExercise(points, activeExercise),
    [points, activeExercise]
  );
  const filteredWorkouts = useMemo(() => {
    const term = query.trim().toLowerCase();
    if (!term) return workouts;
    return workouts.filter(
      (workout) =>
        workout.exercise.toLowerCase().includes(term) ||
        workout.performed_on.includes(term)
    );
  }, [workouts, query]);

  function resetForm() {
    setExercise("");
    setWeightKg("0");
    setSets("3");
    setReps("10");
    setPerformedOn(today());
    setNotes("");
    setEditingId(null);
    setValidationErrors([]);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const input: WorkoutInput = {
      exercise: exercise.trim(),
      weight_kg: Number(weightKg),
      sets: Number(sets),
      reps: Number(reps),
      performed_on: performedOn,
      notes: notes.trim(),
    };
    const errors = validateInput(input);
    if (errors.length > 0) {
      setValidationErrors(errors);
      return;
    }
    setValidationErrors([]);
    setBusy(true);
    try {
      if (editingId === null) {
        const created = await addWorkout(input);
        setWorkouts((current) => [created, ...current]);
      } else {
        const updated = await updateWorkout(editingId, input);
        setWorkouts((current) =>
          current.map((item) => (item.id === updated.id ? updated : item))
        );
      }
      resetForm();
      setError("");
      setPage("history");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "保存に失敗しました");
    } finally {
      setBusy(false);
    }
  }

  function startEdit(workout: Workout) {
    setEditingId(workout.id);
    setExercise(workout.exercise);
    setWeightKg(String(workout.weight_kg));
    setSets(String(workout.sets));
    setReps(String(workout.reps));
    setPerformedOn(workout.performed_on);
    setNotes(workout.notes);
    setValidationErrors([]);
    setPage("record");
  }

  async function remove(workout: Workout) {
    try {
      await deleteWorkout(workout.id);
      setWorkouts((current) => current.filter((item) => item.id !== workout.id));
      if (editingId === workout.id) resetForm();
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "削除に失敗しました");
    }
  }

  return (
    <main className="app">
      <header>
        <h1>__TITLE__</h1>
        <p className="subtitle">
          記録 {workouts.length} 件 / 総ボリューム{" "}
          {Math.round(volume).toLocaleString()} kg
        </p>
      </header>

      <nav className="page-nav" aria-label="ページ切り替え">
        <button
          type="button"
          className={page === "record" ? "active" : "secondary"}
          onClick={() => setPage("record")}
        >
          記録
        </button>
        <button
          type="button"
          className={page === "history" ? "active" : "secondary"}
          onClick={() => setPage("history")}
        >
          履歴 ({workouts.length})
        </button>
        <button
          type="button"
          className={page === "analysis" ? "active" : "secondary"}
          onClick={() => setPage("analysis")}
        >
          分析
        </button>
      </nav>

      {error ? (
        <p className="error" role="alert">
          {error}
        </p>
      ) : null}

      {page === "record" ? (
        <section className="page">
          <h2>{editingId === null ? "トレーニングを記録" : "記録を編集"}</h2>
          <form className="workout-form" onSubmit={submit} noValidate>
            <div className="row">
              <label>
                種目
                <input
                  value={exercise}
                  onChange={(event) => setExercise(event.target.value)}
                  placeholder="スクワット"
                  maxLength={100}
                  required
                />
              </label>
              <label>
                日付
                <input
                  type="date"
                  value={performedOn}
                  onChange={(event) => setPerformedOn(event.target.value)}
                  required
                />
              </label>
            </div>
            <div className="row">
              <label>
                重量 (kg)
                <input
                  type="number"
                  min="0"
                  max="1000"
                  step="0.5"
                  value={weightKg}
                  onChange={(event) => setWeightKg(event.target.value)}
                  required
                />
              </label>
              <label>
                セット
                <input
                  type="number"
                  min="1"
                  max="100"
                  value={sets}
                  onChange={(event) => setSets(event.target.value)}
                  required
                />
              </label>
              <label>
                回数
                <input
                  type="number"
                  min="1"
                  max="1000"
                  value={reps}
                  onChange={(event) => setReps(event.target.value)}
                  required
                />
              </label>
            </div>
            <label>
              メモ
              <input
                value={notes}
                onChange={(event) => setNotes(event.target.value)}
                maxLength={2000}
                placeholder="フォーム・調子など"
              />
            </label>
            {validationErrors.length > 0 ? (
              <ul className="validation-errors" role="alert">
                {validationErrors.map((message) => (
                  <li key={message}>{message}</li>
                ))}
              </ul>
            ) : null}
            <div className="actions">
              <button type="submit" disabled={busy}>
                {editingId === null ? "追加" : "更新"}
              </button>
              {editingId !== null ? (
                <button type="button" className="secondary" onClick={resetForm}>
                  キャンセル
                </button>
              ) : null}
            </div>
          </form>
        </section>
      ) : null}

      {page === "history" ? (
        <section className="page">
          <h2>トレーニング履歴</h2>
          <input
            className="filter-input"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="種目・日付で検索"
            aria-label="履歴を検索"
          />
          <ul className="workout-list">
            {filteredWorkouts.map((workout) => (
              <li key={workout.id}>
                <div>
                  <strong>{workout.exercise}</strong>
                  <p className="meta">
                    {workout.performed_on} / {workout.weight_kg}kg × {workout.sets}
                    セット × {workout.reps}回
                  </p>
                  {workout.notes ? (
                    <p className="notes">{workout.notes}</p>
                  ) : null}
                </div>
                <div className="item-actions">
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => startEdit(workout)}
                  >
                    編集
                  </button>
                  <button
                    type="button"
                    className="delete"
                    onClick={() => void remove(workout)}
                    aria-label={`${workout.exercise} を削除`}
                  >
                    削除
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {filteredWorkouts.length === 0 ? (
            <p className="empty">
              {workouts.length === 0
                ? "筋トレ記録はありません。"
                : "条件に一致する記録がありません。"}
            </p>
          ) : null}
        </section>
      ) : null}

      {page === "analysis" ? (
        <section className="page">
          <h2>成長分析</h2>
          <div className="stats-grid">
            <div className="stat">
              <span>記録数</span>
              <strong>{workouts.length}</strong>
            </div>
            <div className="stat">
              <span>総ボリューム</span>
              <strong>{Math.round(volume).toLocaleString()} kg</strong>
            </div>
            <div className="stat">
              <span>最大重量</span>
              <strong>{maxWeight(workouts)} kg</strong>
            </div>
          </div>
          {exercises.length > 0 ? (
            <>
              <label className="exercise-select">
                種目
                <select
                  value={activeExercise}
                  onChange={(event) => setSelectedExercise(event.target.value)}
                >
                  {exercises.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              <ProgressChart points={chartPoints} />
            </>
          ) : (
            <p className="empty">
              記録を追加すると、種目別の成長グラフが表示されます。
            </p>
          )}
        </section>
      ) : null}
    </main>
  );
}
""",
    "frontend/src/styles.css": """:root {
  color-scheme: light dark;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: #0f172a;
  color: #e2e8f0;
}

* {
  box-sizing: border-box;
}

body {
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: start center;
  padding: 48px 16px;
  background: radial-gradient(circle at top, #1e293b, #0f172a 60%);
}

.app {
  width: min(820px, 100%);
  background: rgba(15, 23, 42, 0.92);
  border: 1px solid #334155;
  border-radius: 16px;
  padding: 28px;
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
}

h1 {
  margin: 0 0 4px;
  font-size: 1.8rem;
}

h2 {
  margin: 18px 0 12px;
  font-size: 1.2rem;
}

.subtitle {
  margin: 0 0 20px;
  color: #94a3b8;
}

.page-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 18px;
}

.page-nav button.active {
  background: #38bdf8;
  color: #082f49;
}

.workout-form,
.page {
  display: grid;
  gap: 12px;
}

.row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 12px;
}

label {
  display: grid;
  gap: 6px;
  color: #cbd5e1;
  font-size: 0.9rem;
}

input,
select {
  width: 100%;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid #475569;
  background: #020617;
  color: inherit;
  font-size: 1rem;
}

button {
  border: 0;
  border-radius: 10px;
  padding: 10px 14px;
  background: #38bdf8;
  color: #082f49;
  font-weight: 700;
  cursor: pointer;
}

button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

button.secondary {
  background: #1e293b;
  color: #cbd5e1;
}

.actions {
  display: flex;
  gap: 8px;
}

.filter-input {
  margin-bottom: 4px;
}

.exercise-select {
  max-width: 280px;
}

.workout-list {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: grid;
  gap: 8px;
}

.workout-list li {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-radius: 10px;
  background: #111c33;
  border: 1px solid #263449;
}

.meta,
.notes {
  margin: 4px 0 0;
  color: #94a3b8;
  font-size: 0.9rem;
}

.item-actions {
  display: flex;
  gap: 6px;
}

.delete {
  background: transparent;
  color: #f87171;
  padding: 6px 8px;
}

.error {
  margin: 14px 0 0;
  color: #fca5a5;
  background: rgba(127, 29, 29, 0.35);
  border: 1px solid #7f1d1d;
  padding: 10px 12px;
  border-radius: 10px;
}

.validation-errors {
  margin: 0;
  padding: 10px 12px 10px 28px;
  color: #fca5a5;
  background: rgba(127, 29, 29, 0.3);
  border: 1px solid #7f1d1d;
  border-radius: 10px;
}

.empty {
  color: #94a3b8;
  text-align: center;
  padding: 18px 0 4px;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
}

.stat {
  display: grid;
  gap: 4px;
  padding: 12px 14px;
  border-radius: 10px;
  background: #111c33;
  border: 1px solid #263449;
}

.stat span {
  color: #94a3b8;
  font-size: 0.8rem;
}

.stat strong {
  font-size: 1.15rem;
}

.chart-card {
  padding: 12px;
  border-radius: 12px;
  background: #0b1528;
  border: 1px solid #263449;
}

.progress-chart {
  width: 100%;
  height: auto;
  display: block;
}

.chart-note {
  margin: 8px 0 0;
  color: #94a3b8;
  font-size: 0.85rem;
}
""",
}


FITNESS_PAGE_RULES = (
    (
        "record",
        "記録",
        "種目・重量・セット・回数・日付・メモを登録・編集する",
        ("記録", "登録", "追加", "セット", "重量", "回数", "exercise", "workout"),
    ),
    (
        "history",
        "履歴",
        "過去のトレーニングを検索・編集・削除する",
        ("履歴", "一覧", "検索", "編集", "削除", "history"),
    ),
    (
        "analysis",
        "分析",
        "種目別の最大重量・ボリュームと成長グラフを確認する",
        ("成長", "グラフ", "分析", "統計", "progress", "chart"),
    ),
)
TODO_PAGE_RULES = (
    (
        "tasks",
        "タスク管理",
        "タスクを一覧・追加・完了・削除する",
        ("todo", "タスク", "一覧", "追加", "完了", "削除", "crud"),
    ),
)
SCREEN_SECTIONS = {
    "record": ["workout-form", "validation-errors", "stats-grid"],
    "history": ["history-search", "workout-list", "edit-form"],
    "analysis": ["analytics-summary", "progress-chart", "exercise-filter"],
    "tasks": ["task-form", "validation-errors", "task-list"],
}
REQUIREMENT_LABELS = {
    "fitness": (
        ("種目登録", ("種目", "登録", "exercise")),
        ("セット・重量・回数記録", ("セット", "重量", "回数", "reps", "weight")),
        ("トレーニング履歴", ("履歴", "history")),
        ("成長グラフ", ("成長", "グラフ", "chart", "progress")),
        ("SQLite保存", ("sqlite", "保存")),
    ),
    "todo": (
        ("タスクCRUD", ("todo", "タスク", "crud")),
        ("完了状態", ("完了", "completed", "チェック")),
        ("SQLite保存", ("sqlite", "保存")),
    ),
}


def build_screen_plan(spec: str, kind: str) -> dict:
    lowered = spec.lower()
    rules = FITNESS_PAGE_RULES if kind == "fitness" else TODO_PAGE_RULES
    pages = []
    for key, title, purpose, keywords in rules:
        matched = [word for word in keywords if word in lowered]
        pages.append(
            {
                "key": key,
                "title": title,
                "purpose": purpose,
                "sections": list(SCREEN_SECTIONS[key]),
                "source": "requirements-keywords" if matched else "template-default",
                "matched_keywords": matched,
            }
        )
    matched_requirements = [
        label
        for label, keywords in REQUIREMENT_LABELS[kind]
        if any(word in lowered for word in keywords)
    ]
    features = [
        "crud",
        "form-validation",
        "api-connection",
        "generated-tests",
        "error-auto-fix",
        "readme",
        "local-startup",
        "docker-compose",
    ]
    if kind == "fitness":
        features.extend(["multi-page", "history-search", "progress-chart"])
    return {
        "kind": kind,
        "source": "requirements-keywords",
        "pages": pages,
        "features": features,
        "matched_requirements": matched_requirements or ["基本CRUD"],
    }


def render_screen_plan(plan: dict) -> str:
    lines = []
    for page in plan.get("pages", []):
        sections = " / ".join(page.get("sections", []))
        matched = ", ".join(page.get("matched_keywords", [])) or "template-default"
        lines.append(
            f"- **{page['title']}**: {page['purpose']} "
            f"（セクション: {sections} / 根拠: {matched}）"
        )
    matched_all = ", ".join(plan.get("matched_requirements", []))
    features = ", ".join(plan.get("features", []))
    lines.append(f"- 検出した要件: {matched_all}")
    lines.append(f"- 生成機能: {features}")
    return "\n".join(lines)


def _detect_kind(spec: str) -> str:
    lowered = spec.lower()
    if any(keyword in lowered for keyword in FITNESS_KEYWORDS):
        return "fitness"
    if any(keyword in lowered for keyword in TODO_KEYWORDS):
        return "todo"
    raise WebAppError(
        "生成できるのは TODO アプリまたは筋トレ管理アプリのみです。"
        "仕様に TODO / タスク または 筋トレ / fitness / workout を含めてください"
    )


def detect_web_app_kind(spec: str) -> str:
    if not spec.strip():
        raise WebAppError("spec が空です")
    return _detect_kind(spec)


def _safe_title(title: str | None, spec: str, kind: str = "todo") -> str:
    default = "筋トレ管理" if kind == "fitness" else "TODO App"
    raw = (default if title is None else title).strip()
    raw = re.sub(r"[\x00-\x1f\x7f]", " ", raw)
    raw = re.sub(r'["\'\\<>{}`]', "", raw)
    raw = re.sub(r"\s+", " ", raw).strip()[:80]
    if not raw:
        raise WebAppError("title が空です")
    return raw


def generate_web_app(
    workspace: Path,
    spec: str,
    *,
    title: str | None = None,
    force: bool = False,
) -> WebAppResult:
    if not spec.strip():
        raise WebAppError("spec が空です")
    kind = _detect_kind(spec)
    workspace = workspace.expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    existing = [path for path in workspace.rglob("*") if path.is_file()]
    if existing and not force:
        raise WebAppError(
            f"ワークスペースに既存ファイルがあります: {workspace}（--force で上書き）"
        )
    app_title = _safe_title(title, spec, kind)
    fallback_slug = "fitness-app" if kind == "fitness" else "todo-app"
    slug = re.sub(r"[^a-z0-9]+", "-", workspace.name.lower()).strip("-") or fallback_slug
    description = spec.strip()
    screen_plan = build_screen_plan(spec, kind)
    replacements = {
        "__TITLE__": app_title,
        "__SLUG__": slug,
        "__DESCRIPTION__": description,
        "__SCREEN_PLAN__": render_screen_plan(screen_plan),
    }
    pattern = re.compile("|".join(re.escape(key) for key in replacements))
    templates = FITNESS_TEMPLATES if kind == "fitness" else TEMPLATES
    files: list[str] = []
    for relative, template in sorted(templates.items()):
        content = pattern.sub(lambda match: replacements[match.group(0)], template)
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        files.append(relative)
    return WebAppResult(
        kind=kind,
        title=app_title,
        workspace=str(workspace),
        spec=description,
        files=files,
        screen_plan=screen_plan,
    )
