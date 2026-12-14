"""NetworkX 知识图谱 - 角色关系、阵营、地点"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import networkx as nx
from networkx.readwrite import json_graph


class KnowledgeGraph:
    """NetworkX 知识图谱管理

    使用 MultiDiGraph 支持同一对节点间的多条有向边。
    序列化采用 JSON 格式（比 pickle 更安全、可读）。
    """

    def __init__(self) -> None:
        self.graph: nx.MultiDiGraph = nx.MultiDiGraph()

    # ========== 节点操作 ==========

    def add_character(self, character_id: str, name: str, **attrs: Any) -> None:
        """添加角色节点"""
        self.graph.add_node(
            character_id, type="character", name=name, **attrs
        )

    def add_faction(self, faction_id: str, name: str, **attrs: Any) -> None:
        """添加阵营/势力节点"""
        self.graph.add_node(
            faction_id, type="faction", name=name, **attrs
        )

    def add_location(self, location_id: str, name: str, **attrs: Any) -> None:
        """添加地点节点"""
        self.graph.add_node(
            location_id, type="location", name=name, **attrs
        )

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        """获取节点属性"""
        if node_id not in self.graph:
            return None
        return dict(self.graph.nodes[node_id])

    def get_nodes_by_type(self, node_type: str) -> list[dict[str, Any]]:
        """按类型获取所有节点"""
        results = []
        for node_id, attrs in self.graph.nodes(data=True):
            if attrs.get("type") == node_type:
                results.append({"id": node_id, **attrs})
        return results

    # ========== 边操作 ==========

    def add_relationship(
        self,
        char1_id: str,
        char2_id: str,
        rel_type: str,
        intensity: int,
        chapter: int,
        **attrs: Any,
    ) -> None:
        """添加角色关系边"""
        key = f"{rel_type}_{chapter}"
        self.graph.add_edge(
            char1_id,
            char2_id,
            key=key,
            edge_type="relationship",
            type=rel_type,
            intensity=intensity,
            chapter=chapter,
            **attrs,
        )

    def add_affiliation(
        self,
        character_id: str,
        faction_id: str,
        role: str = "member",
        chapter: int = 1,
        **attrs: Any,
    ) -> None:
        """添加角色-阵营隶属边"""
        key = f"affiliation_{chapter}"
        self.graph.add_edge(
            character_id,
            faction_id,
            key=key,
            edge_type="affiliation",
            role=role,
            chapter=chapter,
            **attrs,
        )

    def add_location_transition(
        self,
        loc1_id: str,
        loc2_id: str,
        distance: str = "",
        chapter: int = 1,
        **attrs: Any,
    ) -> None:
        """添加地点间过渡边"""
        key = f"transition_{chapter}"
        self.graph.add_edge(
            loc1_id,
            loc2_id,
            key=key,
            edge_type="transition",
            distance=distance,
            chapter=chapter,
            **attrs,
        )

    # ========== 查询 ==========

    def get_relationships(self, character_id: str) -> list[dict[str, Any]]:
        """查询角色的所有关系（出边 + 入边）"""
        if character_id not in self.graph:
            return []

        results: list[dict[str, Any]] = []

        # 出边
        for _, target, _key, data in self.graph.out_edges(
            character_id, data=True, keys=True
        ):
            if data.get("edge_type") == "relationship":
                results.append({"source": character_id, "target": target, **data})

        # 入边
        for source, _, _key, data in self.graph.in_edges(
            character_id, data=True, keys=True
        ):
            if data.get("edge_type") == "relationship":
                results.append({"source": source, "target": character_id, **data})

        return results

    def get_latest_relationship(
        self, char1_id: str, char2_id: str
    ) -> dict[str, Any] | None:
        """获取两个角色之间最新的关系"""
        edges = []
        if self.graph.has_node(char1_id) and self.graph.has_node(char2_id):
            # 双向查找
            for u, v in [(char1_id, char2_id), (char2_id, char1_id)]:
                if self.graph.has_edge(u, v):
                    for _key, data in self.graph[u][v].items():
                        if data.get("edge_type") == "relationship":
                            edges.append(
                                {"source": u, "target": v, **data}
                            )
        if not edges:
            return None
        return max(edges, key=lambda e: e.get("chapter", 0))

    def find_shortest_path(
        self, loc1: str, loc2: str
    ) -> list[str] | None:
        """查找地点间最短路径"""
        try:
            return nx.shortest_path(self.graph, loc1, loc2)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None

    def get_faction_members(self, faction_id: str) -> list[str]:
        """查询阵营成员（所有 affiliation 入边的来源节点）"""
        if faction_id not in self.graph:
            return []
        members = []
        for source, _, _key, data in self.graph.in_edges(
            faction_id, data=True, keys=True
        ):
            if data.get("edge_type") == "affiliation":
                members.append(source)
        return members

    # ========== 伏笔操作 ==========

    def add_foreshadowing_node(
        self,
        foreshadowing_id: str,
        planted_chapter: int,
        content: str,
        target_chapter: int = -1,
        status: str = "pending",
        **attrs: Any,
    ) -> None:
        """添加伏笔节点"""
        # Allow callers to override last_mentioned_chapter via attrs
        last_mentioned = attrs.pop("last_mentioned_chapter", planted_chapter)
        self.graph.add_node(
            foreshadowing_id,
            type="foreshadowing",
            planted_chapter=planted_chapter,
            content=content,
            target_chapter=target_chapter,
            status=status,
            last_mentioned_chapter=last_mentioned,
            **attrs,
        )

    def add_foreshadowing_edge(
        self,
        from_id: str,
        to_id: str,
        relation_type: str,
        chapter: int,
        **attrs: Any,
    ) -> None:
        """添加伏笔关系边"""
        key = f"{relation_type}_{chapter}"
        self.graph.add_edge(
            from_id,
            to_id,
            key=key,
            edge_type="foreshadowing_relation",
            relation_type=relation_type,
            chapter=chapter,
            **attrs,
        )

    def get_pending_foreshadowings(self, current_chapter: int) -> list[dict]:
        """获取未回收的伏笔列表，按遗忘优先级排序。

        is_forgotten = 10章未提及。
        """
        results: list[dict] = []
        for node_id, attrs in self.graph.nodes(data=True):
            if attrs.get("type") != "foreshadowing":
                continue
            if attrs.get("status") != "pending":
                continue

            planted = attrs.get("planted_chapter", 0)
            last_mention = attrs.get("last_mentioned_chapter", planted)
            chapters_since = current_chapter - last_mention

            results.append({
                "foreshadowing_id": node_id,
                "content": attrs.get("content", ""),
                "planted_chapter": planted,
                "target_chapter": attrs.get("target_chapter", -1),
                "chapters_since_plant": current_chapter - planted,
                "last_mentioned_chapter": last_mention,
                "is_forgotten": chapters_since >= 10,
            })

        # 按即将遗忘 + 距埋设章数排序
        results.sort(key=lambda x: (-int(x["is_forgotten"]), -x["chapters_since_plant"]))
        return results

    def mark_foreshadowing_collected(
        self,
        foreshadowing_id: str,
        collected_chapter: int,
    ) -> None:
        """标记伏笔已回收"""
        if foreshadowing_id in self.graph:
            self.graph.nodes[foreshadowing_id]["status"] = "collected"
            self.graph.nodes[foreshadowing_id]["collected_chapter"] = collected_chapter

    def update_foreshadowing_mention(
        self,
        foreshadowing_id: str,
        chapter: int,
    ) -> None:
        """更新伏笔最后提及章节"""
        if foreshadowing_id in self.graph:
            self.graph.nodes[foreshadowing_id]["last_mentioned_chapter"] = chapter

    def get_foreshadowing_stats(self) -> dict:
        """获取伏笔统计信息。

        Returns:
            dict with keys: total, collected, pending, abandoned, forgotten_count
        """
        total = 0
        collected = 0
        pending = 0
        abandoned = 0
        forgotten = 0

        for _node_id, attrs in self.graph.nodes(data=True):
            if attrs.get("type") != "foreshadowing":
                continue
            total += 1
            status = attrs.get("status", "pending")
            if status == "collected":
                collected += 1
            elif status == "abandoned":
                abandoned += 1
            else:
                pending += 1
                # Check if forgotten (no last_mentioned_chapter info available
                # without current_chapter, so use a heuristic: if planted but
                # last_mentioned == planted and planted is far from latest chapter)
                # For stats, we just count nodes explicitly marked or never updated.

        return {
            "total": total,
            "collected": collected,
            "pending": pending,
            "abandoned": abandoned,
            "forgotten_count": forgotten,
        }

    # ========== 序列化 ==========

    @staticmethod
    def _supports_edges_kwarg(fn: Any) -> bool:
        import inspect

        try:
            return "edges" in inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return False

    def save(self, path: str) -> None:
        """保存为 JSON 文件（固定 edges="links" 保证 NetworkX 3.3/3.4/3.6+ 跨版本格式一致）。"""
        if self._supports_edges_kwarg(json_graph.node_link_data):
            data = json_graph.node_link_data(self.graph, edges="links")
        else:
            data = json_graph.node_link_data(self.graph)
        file_path = Path(path)
        # 使用 .json 后缀，即使传入 .pkl 也写 JSON
        if file_path.suffix == ".pkl":
            file_path = file_path.with_suffix(".json")
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, path: str) -> "KnowledgeGraph":
        """从 JSON 文件加载（对称兼容旧版 "links" 与新版 "edges" 两种序列化格式）。"""
        kg = cls()
        file_path = Path(path)
        # 兼容 .pkl 后缀（实际存 .json）
        if file_path.suffix == ".pkl":
            json_path = file_path.with_suffix(".json")
            if json_path.exists():
                file_path = json_path
        if not file_path.exists():
            return kg
        with open(file_path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            has_edges_kw = cls._supports_edges_kwarg(json_graph.node_link_graph)
            if "links" in data and "edges" not in data:
                if has_edges_kw:
                    kg.graph = json_graph.node_link_graph(
                        data, multigraph=True, directed=True, edges="links"
                    )
                else:
                    kg.graph = json_graph.node_link_graph(
                        data, multigraph=True, directed=True
                    )
            elif "edges" in data and "links" not in data:
                if has_edges_kw:
                    kg.graph = json_graph.node_link_graph(
                        data, multigraph=True, directed=True, edges="edges"
                    )
                else:
                    # 旧版 NX <3.4 读新版 "edges" 文件时归一化为 "links"
                    normalized = {**data, "links": data["edges"]}
                    kg.graph = json_graph.node_link_graph(
                        normalized, multigraph=True, directed=True
                    )
            else:
                kg.graph = json_graph.node_link_graph(
                    data, multigraph=True, directed=True
                )
        return kg

    def close(self) -> None:
        """释放资源（NetworkX 是内存图，清空即可）"""
        self.graph.clear()

    def __enter__(self) -> "KnowledgeGraph":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
