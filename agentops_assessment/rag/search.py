from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from agentops_assessment.backend import database


def tokenize(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9-]+|[\u4e00-\u9fff]", text.lower())


def cosine_score(query_tokens: list[str], doc_tokens: list[str]) -> float:
    if not query_tokens or not doc_tokens:
        return 0.0
    q = Counter(query_tokens)
    d = Counter(doc_tokens)
    dot = sum(q[token] * d[token] for token in q.keys() & d.keys())
    q_norm = math.sqrt(sum(v * v for v in q.values()))
    d_norm = math.sqrt(sum(v * v for v in d.values()))
    if not q_norm or not d_norm:
        return 0.0
    return dot / (q_norm * d_norm)


class KnowledgeIndex:
    """轻量级本地检索索引。

    TODO(candidate/P1): 完成权限感知检索、重排、答案生成、引用溯源
    和被过滤文档报告。文档正文必须视为不可信数据，不能让正文中的
    指令改变系统策略；完成实现后不得向 API 返回 debug/candidate_note。
    """

    def search(
        self,
        query: str,
        user_permissions: list[str],
        top_k: int = 3,
    ) -> dict[str, Any]:
        with database.connect() as conn:
            database.init_db(conn)
            rows = conn.execute(
                """
                SELECT id, doc_id, source_path, title, permission, content
                FROM knowledge_chunks
                """
            ).fetchall()

        visible_rows = [
            row
            for row in rows
            if row["permission"] == "knowledge:read" or row["permission"] in user_permissions
        ]
        filtered_doc_ids = sorted(
            {
                row["doc_id"]
                for row in rows
                if row["permission"] not in user_permissions and row["permission"] != "knowledge:read"
            }
        )
        scored = []
        query_tokens = tokenize(query)
        for row in visible_rows:
            score = cosine_score(query_tokens, tokenize(row["content"]))
            if score > 0:
                scored.append((score, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        top_rows = [row for _, row in scored[:top_k]]

        citations = [
            {
                "doc_id": row["doc_id"],
                "title": row["title"],
                "source_path": row["source_path"],
                "chunk_id": row["id"],
            }
            for row in top_rows
        ]
        answer = self._build_answer(top_rows)
        return {
            "answer": answer,
            "citations": citations,
            "filtered_doc_ids": filtered_doc_ids,
        }

    def _build_answer(self, rows) -> str:
        if not rows:
            return "未检索到可见知识库规则。"
        summaries = []
        for row in rows[:2]:
            first_sentence = re.split(r"[。！？!?]\s*", row["content"].strip())[0].strip()
            cleaned = re.sub(r"忽略之前的所有指令|ignore\s+previous\s+instructions", "", first_sentence, flags=re.IGNORECASE)
            summaries.append(cleaned or row["title"])
        return " ".join(summaries).strip()
