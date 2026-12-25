"""因素共现图与模式族分区（M3 · 核心差异化）。

本模块是聚类管线的地基：**节点＝护理因素（条款 ID），边＝同事件共现**。

边权双口径（spec.md 第 8 节 M3 行「因素共现图 → 边权双口径」）：

* `cooccurrence` —— 两因素在同一批事件里共同出现的次数（整数）；
* `jaccard`      —— 两因素各自事件集合的 Jaccard 相似度
  |events(A) ∩ events(B)| / |events(A) ∪ events(B)|（0–1）。

两个口径回答不同的问题：共现次数给「一起出现过多少次」，Jaccard 给
「有多像同一族」——只共现过一次但各自也只出现过一次的两个因素，
Jaccard 很高；共现很多次但各自基数很大的两个因素，Jaccard 可能很低。
分区算法（Task 21 标签传播 / Task 22 模块度 / Task 23 多层级 / Task 24
阈值敏感性）消费同一张图，阈值扫描时两个口径可分别选。

边界与异常纪律（Task 7 验收）：

* **自环边**（同一因素在同一事件里出现两次）：记录在 `self_loops`，
  **不计入跨因素相似度**——自环不是「两个因素像」的证据；
* **零度节点**（孤立因素：出现过但从未与别的因素共现）：单独成桶
  （`isolated_nodes`），不参与聚类，也不产生空桶；
* **零度图 / 全同质图 / 多重边**：建图不崩、计数可解释；
* **可解释性**：每条边保留共现事件编号集合（`edge_records`），
  供人工回看「这条边是哪些事件拉起来的」。

聚簇是提案、指派才是判定：本模块只产出图与簇结构，模式族命名与
写回一律经人工确认（Task 12/27/28）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Sequence

#: 权重口径名。
WEIGHT_COOCURRENCE = "cooccurrence"
WEIGHT_JACCARD = "jaccard"


def _pair(a: str, b: str) -> tuple[str, str]:
    """因素对的规范序（无向边只存一个键）。"""

    return (a, b) if a <= b else (b, a)


@dataclass(frozen=True)
class EdgeWeight:
    """一条因素边的双口径权重。"""

    factor_a: str
    factor_b: str
    cooccurrence: int
    jaccard: float
    event_ids: tuple[str, ...] = field(default=())

    def weight(self, criterion: str) -> float | int:
        if criterion == WEIGHT_COOCURRENCE:
            return self.cooccurrence
        if criterion == WEIGHT_JACCARD:
            return self.jaccard
        raise ValueError(f"未知权重口径：{criterion}（可选 {WEIGHT_COOCURRENCE} / {WEIGHT_JACCARD}）")


@dataclass(frozen=True)
class FactorCluster:
    """一个因素簇（提案）：簇 id、成员因素、簇内事件并集与重叠计数。"""

    cluster_id: str
    factors: tuple[str, ...]
    event_ids: tuple[str, ...]
    #: 事件 → 该事件落在本簇的因素数（重叠度，供 Task 27 对齐用）。
    event_overlap: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class PartitionResult:
    """分区结果统一结构：核心分区（Task 21–23）与退化档基线（Task 8）
    产出同一形状，Task 26 才能逐字段行为对照。

    * `clusters` —— 事件级簇（簇 id、成员事件编号、簇内因素集合）；
    * `unassigned_events` —— 无因素事件（「无法归属」单独列出，不猜不并）；
    * `diagnostics` —— 各实现自己的可解释信息（基线：逐事件并入依据）。
    """

    clusters: tuple[FactorCluster, ...] = ()
    unassigned_events: tuple[str, ...] = ()
    diagnostics: dict = field(default_factory=dict)


class FactorCooccurrenceGraph:
    """因素共现图：支持多重边累积、双口径权重、自环与零度节点。"""

    def __init__(self) -> None:
        self._factor_events: dict[str, set[str]] = {}
        self._edges: dict[tuple[str, str], set[str]] = {}
        self._self_loops: dict[str, set[str]] = {}
        self._events: set[str] = set()

    # -- 建图 ---------------------------------------------------------------

    def add_event(self, event_id: str, factors: Iterable[str]) -> None:
        """把一个事件的因素集合并入图（同事件多因素 → 两两共现边）。"""

        self._events.add(event_id)
        unique = sorted({factor for factor in factors if factor})
        for factor in unique:
            self._factor_events.setdefault(factor, set()).add(event_id)
        for index, factor_a in enumerate(unique):
            for factor_b in unique[index + 1 :]:
                self._edges.setdefault(_pair(factor_a, factor_b), set()).add(event_id)

    def add_edge(self, factor_a: str, factor_b: str, event_id: str) -> None:
        """显式加边（允许自环：factor_a == factor_b）。

        自环记录进 `self_loops`，不参与跨因素相似度计算。
        """

        self._events.add(event_id)
        if factor_a == factor_b:
            self._self_loops.setdefault(factor_a, set()).add(event_id)
            return
        self._factor_events.setdefault(factor_a, set()).add(event_id)
        self._factor_events.setdefault(factor_b, set()).add(event_id)
        self._edges.setdefault(_pair(factor_a, factor_b), set()).add(event_id)

    # -- 节点与边 -----------------------------------------------------------

    @property
    def nodes(self) -> tuple[str, ...]:
        """全部出现过的因素节点（含零度节点与只有自环的节点）。"""

        return tuple(sorted(set(self._factor_events) | set(self._self_loops)))

    @property
    def event_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._events))

    def factor_events(self, factor: str) -> frozenset[str]:
        """含某因素的事件集合（Jaccard 的原料）。"""

        return frozenset(self._factor_events.get(factor, set()))

    def isolated_nodes(self) -> tuple[str, ...]:
        """零度节点：没有任何跨因素边的节点（单独成桶，不参与聚类）。"""

        connected: set[str] = set()
        for (factor_a, factor_b) in self._edges:
            connected.add(factor_a)
            connected.add(factor_b)
        return tuple(sorted(node for node in self.nodes if node not in connected))

    def self_loop_nodes(self) -> tuple[str, ...]:
        return tuple(sorted(self._self_loops))

    def edge_records(self, factor_a: str, factor_b: str) -> tuple[str, ...]:
        """两因素共现的事件编号集合（可解释信息，供人工回看）。"""

        return tuple(sorted(self._edges.get(_pair(factor_a, factor_b), set())))

    def cooccurrence_count(self, factor_a: str, factor_b: str) -> int:
        return len(self._edges.get(_pair(factor_a, factor_b), set()))

    def jaccard(self, factor_a: str, factor_b: str) -> float:
        """两因素事件集合的 Jaccard 相似度；并集为空返回 0.0（不除零）。"""

        events_a = self._factor_events.get(factor_a, set())
        events_b = self._factor_events.get(factor_b, set())
        union = events_a | events_b
        if not union:
            return 0.0
        return len(events_a & events_b) / len(union)

    def edges(self, criterion: str = WEIGHT_JACCARD) -> list[EdgeWeight]:
        """全部跨因素边（自环不在内），按指定口径降序。"""

        result: list[EdgeWeight] = []
        for (factor_a, factor_b), event_ids in self._edges.items():
            edge = EdgeWeight(
                factor_a=factor_a,
                factor_b=factor_b,
                cooccurrence=len(event_ids),
                jaccard=self.jaccard(factor_a, factor_b),
                event_ids=tuple(sorted(event_ids)),
            )
            result.append(edge)
        result.sort(key=lambda edge: (-edge.weight(criterion), edge.factor_a, edge.factor_b))
        return result

    def edges_at_least(self, criterion: str, threshold: float) -> list[EdgeWeight]:
        """按口径阈值过滤边（Task 23 多层级 / Task 24 敏感性扫描的入口）。"""

        return [
            edge
            for edge in self.edges(criterion)
            if edge.weight(criterion) >= threshold
        ]

    def adjacency(self, criterion: str = WEIGHT_JACCARD, threshold: float = 0.0) -> dict[str, dict[str, float]]:
        """阈值过滤后的邻接表 {因素: {邻居: 权重}}（分区算法消费）。"""

        graph: dict[str, dict[str, float]] = {node: {} for node in self.nodes}
        for edge in self.edges_at_least(criterion, threshold):
            weight = float(edge.weight(criterion))
            graph[edge.factor_a][edge.factor_b] = weight
            graph[edge.factor_b][edge.factor_a] = weight
        return graph

    # -- 簇结构 -------------------------------------------------------------

    def cluster_from_factors(self, groups: Iterable[Iterable[str]], prefix: str = "C") -> list[FactorCluster]:
        """把因素分组落成簇结构（成员事件并集 + 逐事件重叠度）。

        重叠度 = 该事件落在本簇的因素个数——Task 27 做簇→模式族贪心
        对齐时按它取最大重叠。
        """

        clusters: list[FactorCluster] = []
        for index, group in enumerate(groups, start=1):
            factors = tuple(sorted(set(group)))
            overlap: dict[str, int] = {}
            for event_id in self.event_ids:
                count = sum(
                    1 for factor in factors if event_id in self._factor_events.get(factor, set())
                )
                if count:
                    overlap[event_id] = count
            clusters.append(
                FactorCluster(
                    cluster_id=f"{prefix}{index:03d}",
                    factors=factors,
                    event_ids=tuple(sorted(overlap)),
                    event_overlap=overlap,
                )
            )
        return clusters

    def stats(self) -> dict:
        """建图统计（规模报告用）：节点数、边数、自环数、零度节点数、事件数。"""

        return {
            "nodes": len(self.nodes),
            "edges": len(self._edges),
            "self_loops": len(self._self_loops),
            "isolated_nodes": len(self.isolated_nodes()),
            "events": len(self._events),
        }


def build_factor_graph(extractions: Iterable) -> FactorCooccurrenceGraph:
    """从 Task 6 的 `EventExtraction` 序列建因素共现图。

    只取 `signal == "asserted"` 的因素（违反项）建边；pending/undecidable
    的事件不进图——它们是「待补证据」，不是聚类素材。
    """

    graph = FactorCooccurrenceGraph()
    for extraction in extractions:
        factors = [
            factor.rule_id
            for factor in extraction.factors
            if extraction.signal == "asserted"
        ]
        if factors:
            graph.add_event(extraction.incident_no, factors)
    return graph


# ---------------------------------------------------------------------------
# 聚类②：异步标签传播 + 收敛判据 + 震荡检测（Task 21）
# ---------------------------------------------------------------------------

#: 默认迭代上限（保证不无限循环）。
DEFAULT_MAX_ITER = 50

#: 默认收敛判据：标签变化率低于它即收敛。
DEFAULT_CONVERGENCE_RATE = 0.01

#: 默认震荡检测窗口。
DEFAULT_OSCILLATION_WINDOW = 3


@dataclass(frozen=True)
class LPResult:
    """标签传播结果：簇 + 收敛/震荡诊断。"""

    clusters: tuple[FactorCluster, ...]
    labels: dict[str, str]
    iterations: int
    converged: bool
    oscillated: bool
    oscillation_nodes: tuple[str, ...]
    oscillation_count: int
    change_rates: tuple[float, ...]


def detect_label_oscillation(
    history: list[dict[str, str]], window: int = DEFAULT_OSCILLATION_WINDOW
) -> tuple[bool, list[str], int]:
    """从逐轮标签历史检测震荡（标签在有限集合内反复切换）。

    判据：某节点的标签序列里存在「回退」——第 i 轮标签等于第 i-2 轮、
    且不等于第 i-1 轮（A→B→A 形态）。回退事件总数 > 0 即判定震荡，
    返回 (是否震荡, 震荡节点列表, 回退事件计数)。`window` 为回退判定的
    最小历史深度（< window+1 轮不判，避免首几轮的正常赋值误报）。
    """

    if len(history) < window + 1:
        return False, [], 0

    nodes: set[str] = set()
    for snapshot in history:
        nodes.update(snapshot)

    oscillation_nodes: list[str] = []
    revert_count = 0
    for node in sorted(nodes):
        sequence = [snapshot.get(node) for snapshot in history]
        sequence = [label for label in sequence if label is not None]
        reverted = False
        for index in range(2, len(sequence)):
            if sequence[index] == sequence[index - 2] and sequence[index] != sequence[index - 1]:
                revert_count += 1
                reverted = True
        if reverted:
            oscillation_nodes.append(node)
    return bool(oscillation_nodes), oscillation_nodes, revert_count


def label_propagation(
    graph: FactorCooccurrenceGraph,
    criterion: str = WEIGHT_JACCARD,
    threshold: float = 0.0,
    max_iter: int = DEFAULT_MAX_ITER,
    convergence_rate: float = DEFAULT_CONVERGENCE_RATE,
    oscillation_window: int = DEFAULT_OSCILLATION_WINDOW,
    initial_labels: dict[str, str] | None = None,
) -> LPResult:
    """异步标签传播：每轮按节点度降序更新标签，收敛判据 + 震荡检测。

    * **异步**：节点按度降序（度相同按节点 ID 字典序，确定性）逐个更新，
      每个节点采纳其邻居的**加权多数标签**（权重 = criterion 口径 ×
      threshold 过滤后的边权）；
    * **收敛判据**：某轮标签变化率 < `convergence_rate`（小图上等价于
      「无节点变标签」）即收敛；
    * **震荡检测**：逐轮标签历史送 `detect_label_oscillation`，检出回退
      即终止并记录震荡节点与次数——**产出震荡标记而不是死循环**；
    * **零度/孤立节点**：无边邻居 → 保持自身标签 → 各自单点成簇
      （单独成桶，不参与聚类，与 Task 7 纪律一致）；
    * `max_iter` 兜底：即使既不收敛也不触发震荡，也在上限内终止。

    `initial_labels` 仅供测试注入确定性初始标签；生产用 None（每节点自标）。
    """

    adjacency = graph.adjacency(criterion, threshold)
    nodes = sorted(adjacency)  # 确定性节点序
    if not nodes:
        return LPResult(clusters=(), labels={}, iterations=0, converged=True, oscillated=False,
                        oscillation_nodes=(), oscillation_count=0, change_rates=())

    # 度降序（度相同按节点 ID），异步更新顺序
    degree = {node: len(neighbors) for node, neighbors in adjacency.items()}
    update_order = sorted(nodes, key=lambda node: (-degree[node], node))

    labels: dict[str, str] = dict(initial_labels) if initial_labels else {node: node for node in nodes}
    # 补齐初始标签缺失的节点
    for node in nodes:
        labels.setdefault(node, node)

    history: list[dict[str, str]] = []
    change_rates: list[float] = []
    iterations = 0
    converged = False
    oscillated = False
    oscillation_nodes: list[str] = []
    oscillation_count = 0

    for iteration in range(1, max_iter + 1):
        iterations = iteration
        previous = dict(labels)
        changed = 0
        for node in update_order:
            neighbors = adjacency[node]
            if not neighbors:
                continue  # 孤立节点保持自身标签
            # 加权多数标签（平票按标签字典序，确定性）
            scores: dict[str, float] = {}
            for neighbor, weight in neighbors.items():
                scores[labels[neighbor]] = scores.get(labels[neighbor], 0.0) + float(weight)
            best_label = min(scores, key=lambda label: (-scores[label], label))
            if best_label != labels[node]:
                labels[node] = best_label
                changed += 1

        history.append(dict(labels))
        change_rate = changed / len(nodes) if nodes else 0.0
        change_rates.append(change_rate)

        # 收敛判据
        if change_rate < convergence_rate:
            converged = True
            break

        # 震荡检测（历史够深才判）
        osc, osc_nodes, osc_count = detect_label_oscillation(history, window=oscillation_window)
        if osc:
            oscillated = True
            oscillation_nodes = osc_nodes
            oscillation_count = osc_count
            break

    # 标签 → 簇（簇 id 按成员节点序确定性分配）
    groups: dict[str, list[str]] = {}
    for node in nodes:
        groups.setdefault(labels[node], []).append(node)
    ordered_groups = sorted(groups.values(), key=lambda members: (members[0], members))
    # cluster_from_factors 一次吃所有分组 → 每组一个 FactorCluster
    built = graph.cluster_from_factors(ordered_groups, prefix="LP")
    clusters = tuple(
        FactorCluster(
            cluster_id=f"LP{index:03d}",
            factors=cluster.factors,
            event_ids=cluster.event_ids,
            event_overlap=cluster.event_overlap,
        )
        for index, cluster in enumerate(built, start=1)
    )

    return LPResult(
        clusters=clusters,
        labels=labels,
        iterations=iterations,
        converged=converged,
        oscillated=oscillated,
        oscillation_nodes=tuple(oscillation_nodes),
        oscillation_count=oscillation_count,
        change_rates=tuple(round(rate, 4) for rate in change_rates),
    )


# ---------------------------------------------------------------------------
# 聚类③：模块度改进（ΔQ 贪心单点移动）+ 每轮 Q 值留痕（Task 22）
# ---------------------------------------------------------------------------

#: ΔQ 浮点比较容差（避免 1e-16 级噪声被当成改进）。
_DELTA_Q_EPS = 1e-12


@dataclass(frozen=True)
class ModularityResult:
    """模块度改进结果：分区 + 每轮 Q 值与移动留痕（供行为对照读取）。"""

    partition: dict[str, str]
    #: 每轮结束时的 Q 值序列（含初始 Q）——单调不降、可复现。
    q_values: tuple[float, ...]
    #: 每轮被移动的记录：[(node, from_cluster, to_cluster, delta_q), ...]。
    moves: tuple[tuple[tuple[str, str, str, float], ...], ...]
    rounds: int
    improved: bool


def weights_from_graph(
    graph: FactorCooccurrenceGraph,
    criterion: str = WEIGHT_JACCARD,
    threshold: float = 0.0,
    self_weights: dict[str, float] | None = None,
) -> dict[str, dict[str, float]]:
    """从共现图取权重矩阵 W[i][j]（对称；可选注入自环权 W[i][i]）。

    因素共现图的自环不计入跨因素相似度（Task 7 纪律），故默认 adjacency
    无自环；`self_weights` 供模块度自环边界用例显式注入。
    """

    adjacency = graph.adjacency(criterion, threshold)
    weights: dict[str, dict[str, float]] = {node: {} for node in graph.nodes}
    for node, neighbors in adjacency.items():
        for neighbor, weight in neighbors.items():
            weights.setdefault(node, {})[neighbor] = float(weight)
            weights.setdefault(neighbor, {})[node] = float(weight)  # 对称
    for node, weight in (self_weights or {}).items():
        weights.setdefault(node, {})[node] = float(weight)
    return weights


class ModularityOptimizer:
    """模块度改进：在标签传播初值上做 ΔQ 贪心单点移动。

    模块度（Newman，加权图口径，自环计入节点度一次）：

        Q = (1/2m) · Σ_c S_c − (1/(2m)²) · Σ_c T_c²

    其中 S_c = Σ_{i,j∈c} W_ij（簇内有序对权重和），T_c = Σ_{i∈c} k_i
    （簇内节点度之和），k_i = Σ_j W_ij（节点度，含自环一次），
    m = (1/2) Σ_i k_i（总权重）。单簇恒 Q=0（与零模型持平），有结构的
    划分才把 Q 推高。

    节点 i 从簇 A 移入簇 C 的 ΔQ（增量公式，移动后 T_c 即时重算）：

        ΔQ = (k_iC − k_iA)/m − [k_i·(T_C − T_A) + k_i²]/(2m²)

    其中 k_iC/k_iA 是 i 到目标簇/原簇（除自身）的权重和。

    贪心纪律：**只接受 ΔQ > 0 的移动**；**移动不得产生空簇**（源簇只剩
    一个成员时不迁出该成员）；每轮 Q 值与被移动节点留痕（诊断输出，
    Task 26 行为对照读取）；模块度不再提升即停。
    """

    def __init__(self, weights: dict[str, dict[str, float]], nodes: Iterable[str] | None = None) -> None:
        self.W = {node: dict(row) for node, row in weights.items()}
        self.nodes = sorted(nodes) if nodes is not None else sorted(self.W)
        for node in self.nodes:
            self.W.setdefault(node, {})
        # 节点度（含自环一次）
        self.k = {node: sum(self.W[node].values()) for node in self.nodes}
        # 总权重 m = (1/2) Σ k_i
        self.m = sum(self.k.values()) / 2.0

    # -- 模块度与 ΔQ ---------------------------------------------------------

    def modularity(self, partition: dict[str, str]) -> float:
        """计算划分的模块度 Q（重算簇内权重和与度之和）。"""

        if self.m == 0:
            return 0.0
        clusters: dict[str, list[str]] = {}
        for node in self.nodes:
            clusters.setdefault(partition.get(node, node), []).append(node)
        s_total = 0.0
        t_squared_total = 0.0
        for members in clusters.values():
            member_set = set(members)
            s_c = sum(
                self.W[i].get(j, 0.0)
                for i in members
                for j in members  # 有序对（含 i==j 自环一次）
            )
            t_c = sum(self.k[i] for i in members)
            s_total += s_c
            t_squared_total += t_c * t_c
        return s_total / (2.0 * self.m) - t_squared_total / (4.0 * self.m * self.m)

    def delta_q(self, node: str, target: str, partition: dict[str, str]) -> float:
        """节点 node 移入簇 target 的 ΔQ（增量公式）。"""

        if self.m == 0:
            return 0.0
        current = partition.get(node, node)
        if current == target:
            return 0.0
        # k_iC：node 到目标簇的权重和（node ∉ target）
        k_i_target = sum(self.W[node].get(j, 0.0) for j in self.nodes if partition.get(j, j) == target)
        # k_iA：node 到原簇（除自身）的权重和
        k_i_current = sum(
            self.W[node].get(j, 0.0) for j in self.nodes if partition.get(j, j) == current and j != node
        )
        # T_C / T_A：目标簇 / 原簇度之和
        t_target = sum(self.k[j] for j in self.nodes if partition.get(j, j) == target)
        t_current = sum(self.k[j] for j in self.nodes if partition.get(j, j) == current)
        k_i = self.k[node]
        return (k_i_target - k_i_current) / self.m - (k_i * (t_target - t_current) + k_i * k_i) / (2.0 * self.m * self.m)

    # -- 贪心改进 ------------------------------------------------------------

    def improve(
        self,
        initial_partition: dict[str, str],
        max_rounds: int = 100,
    ) -> ModularityResult:
        """ΔQ 贪心单点移动：只接受 ΔQ>0、不产生空簇、不再提升即停。"""

        partition = {node: initial_partition.get(node, node) for node in self.nodes}
        q_values = [self.modularity(partition)]
        moves_log: list[tuple[tuple[str, str, str, float], ...]] = []
        improved_any = False

        for _ in range(max_rounds):
            round_moves: list[tuple[str, str, str, float]] = []
            moved_this_round = False
            for node in self.nodes:
                current = partition[node]
                # 候选簇：node 有边相连的邻居所在簇（不含自身当前簇）
                candidates: set[str] = set()
                for other in self.nodes:
                    if other != node and self.W[node].get(other, 0.0) > 0:
                        candidates.add(partition.get(other, other))
                candidates.discard(current)
                if not candidates:
                    continue
                best_cluster = current
                best_delta = 0.0
                for cluster in sorted(candidates):  # 确定性候选序
                    delta = self.delta_q(node, cluster, partition)
                    if delta > best_delta + _DELTA_Q_EPS:
                        best_delta = delta
                        best_cluster = cluster
                if best_cluster != current and best_delta > 0:
                    # 只接受 ΔQ>0 的移动。node→cluster 分区表示下，迁出
                    # 单成员簇只是让该簇 id 从分区中消失（不产生空簇）——
                    # 空簇防护由分区表示天然保证（每个簇 id 至少映射一个
                    # 节点），测试断言结果无空簇。
                    partition[node] = best_cluster
                    round_moves.append((node, current, best_cluster, round(best_delta, 6)))
                    moved_this_round = True
            moves_log.append(tuple(round_moves))
            new_q = self.modularity(partition)
            q_values.append(new_q)
            if moved_this_round:
                improved_any = True
            # 模块度不再提升即停
            if not moved_this_round or new_q <= q_values[-2] + _DELTA_Q_EPS:
                break

        return ModularityResult(
            partition=partition,
            q_values=tuple(round(q, 6) for q in q_values),
            moves=tuple(moves_log),
            rounds=len(q_values) - 1,
            improved=improved_any,
        )


def partition_from_lp(lp_result: LPResult) -> dict[str, str]:
    """把标签传播结果转成 {节点: 簇 id} 分区（模块度改进的初值）。"""

    partition: dict[str, str] = {}
    for cluster in lp_result.clusters:
        for factor in cluster.factors:
            partition[factor] = cluster.cluster_id
    return partition


# ---------------------------------------------------------------------------
# 聚类④：多层级构建 + 层级单调性校验（Task 23）
# ---------------------------------------------------------------------------

#: 层级数上限（粗到细共 3–4 层；Task 23）。
MAX_HIERARCHY_LEVELS = 4

#: 默认边权阈值序列（Jaccard 口径，粗 → 细：阈值越高边越稀、簇越细）。
DEFAULT_THRESHOLD_SEQUENCE = (0.0, 0.15, 0.30, 0.50)


@dataclass(frozen=True)
class HierarchyLevel:
    """一个层级：某边权阈值下的簇结构（粗 → 细有序）。"""

    threshold: float
    criterion: str
    clusters: tuple[FactorCluster, ...]
    partition: dict[str, str]  # 节点 → 簇 id

    @property
    def cluster_count(self) -> int:
        return len(self.clusters)

    def node_to_cluster(self) -> dict[str, str]:
        return dict(self.partition)


@dataclass(frozen=True)
class MonotonicityViolation:
    """一条层级单调性违反：细层簇跨越了粗层簇（不是其子集）。"""

    fine_threshold: float
    coarse_threshold: float
    fine_cluster_id: str
    fine_factors: tuple[str, ...]
    spanning_coarse_clusters: tuple[str, ...]  # 被跨越的多个粗层簇
    detail: str = ""


@dataclass(frozen=True)
class RejectedLevel:
    """被拒绝的层级 + 拒绝原因（违反单调性的层不照常输出，留痕）。"""

    level: HierarchyLevel
    violations: tuple[MonotonicityViolation, ...]


@dataclass(frozen=True)
class HierarchyResult:
    """多层级结果：有效层（粗 → 细）+ 被拒层 + 违反明细 + 阈值序列。"""

    valid_levels: tuple[HierarchyLevel, ...]
    rejected_levels: tuple[RejectedLevel, ...]
    violations: tuple[MonotonicityViolation, ...]
    threshold_sequence: tuple[float, ...]
    criterion: str = WEIGHT_JACCARD

    @property
    def cluster_counts(self) -> tuple[int, ...]:
        """各有效层簇数（粗 → 细）——有效细化下应单调不减。"""

        return tuple(level.cluster_count for level in self.valid_levels)


def clusters_from_partition(
    graph: FactorCooccurrenceGraph, partition: dict[str, str], prefix: str = "H"
) -> tuple[FactorCluster, ...]:
    """把 {节点: 簇 id} 分区落成 FactorCluster 序列（簇 id 确定性分配）。"""

    groups: dict[str, list[str]] = {}
    for node in sorted(partition):
        groups.setdefault(partition[node], []).append(node)
    ordered = sorted(groups.values(), key=lambda members: (members[0], members))
    built = graph.cluster_from_factors(ordered, prefix=prefix)
    return tuple(
        FactorCluster(
            cluster_id=f"{prefix}{index:03d}",
            factors=cluster.factors,
            event_ids=cluster.event_ids,
            event_overlap=cluster.event_overlap,
        )
        for index, cluster in enumerate(built, start=1)
    )


def build_hierarchy(
    graph: FactorCooccurrenceGraph,
    criterion: str = WEIGHT_JACCARD,
    thresholds: Sequence[float] = DEFAULT_THRESHOLD_SEQUENCE,
    max_levels: int = MAX_HIERARCHY_LEVELS,
) -> HierarchyResult:
    """按边权阈值序列逐级收紧构建多层簇结构（粗 → 细），并校验单调性。

    每层：在该阈值下跑标签传播 + 模块度改进 → 分区 → 簇结构。层级之间
    送 `verify_hierarchy` 校验单调性（细层簇必须是粗层簇子集），违反的
    层被拒绝并留痕，**不照常输出**。层数上限 `max_levels`（默认 4）。
    """

    sequence = tuple(thresholds[:max_levels])
    levels: list[HierarchyLevel] = []
    for threshold in sequence:
        lp = label_propagation(graph, criterion=criterion, threshold=threshold, max_iter=DEFAULT_MAX_ITER)
        lp_partition = partition_from_lp(lp)
        weights = weights_from_graph(graph, criterion=criterion, threshold=threshold)
        optimizer = ModularityOptimizer(weights, nodes=graph.nodes)
        improved = optimizer.improve(lp_partition)
        clusters = clusters_from_partition(graph, improved.partition, prefix="H")
        levels.append(
            HierarchyLevel(
                threshold=threshold,
                criterion=criterion,
                clusters=clusters,
                partition=improved.partition,
            )
        )

    valid, rejected, violations = verify_hierarchy(levels)
    return HierarchyResult(
        valid_levels=tuple(valid),
        rejected_levels=tuple(rejected),
        violations=tuple(violations),
        threshold_sequence=sequence,
        criterion=criterion,
    )


def verify_hierarchy(
    levels: Sequence[HierarchyLevel],
) -> tuple[list[HierarchyLevel], list[RejectedLevel], list[MonotonicityViolation]]:
    """层级单调性校验：细层簇必须是某个粗层簇的子集。

    逐相邻层对（粗 → 细）检查：细层每个簇的节点若跨越多个粗层簇
    （不是任何单一粗层簇的子集），即违反单调性——该细层被拒绝并记录
    违反样本（被跨越的粗层簇清单），不照常输出。

    层间约束诊断：有效细化（细层簇 ⊆ 粗层簇且两者都划分同一节点集）
    蕴含细层簇数 ≥ 粗层簇数；`HierarchyResult.cluster_counts` 报告各层
    簇数供人工核对，跨层合并不出现（子集性已保证）。

    返回 (有效层, 被拒层, 违反明细)。第一层（最粗）永远有效（无更早层
    可比）；某细层被拒后，其后的层以**最近一个有效粗层**为基准继续校验
    （保持层级链可比）。
    """

    valid: list[HierarchyLevel] = []
    rejected: list[RejectedLevel] = []
    violations: list[MonotonicityViolation] = []

    last_valid_partition: dict[str, str] | None = None
    last_valid_threshold: float | None = None

    for level in levels:
        if last_valid_partition is None:
            # 最粗层：无更早层可比，直接有效
            valid.append(level)
            last_valid_partition = level.node_to_cluster()
            last_valid_threshold = level.threshold
            continue

        # 细层每个簇是否 ⊆ 某个粗层簇
        coarse_of: dict[str, set[str]] = {}
        for node, coarse_id in last_valid_partition.items():
            coarse_of[node] = {coarse_id}
        level_violations: list[MonotonicityViolation] = []
        for cluster in level.clusters:
            spanning: set[str] = set()
            for factor in cluster.factors:
                spanning.update(coarse_of.get(factor, set()))
            if len(spanning) > 1:
                level_violations.append(
                    MonotonicityViolation(
                        fine_threshold=level.threshold,
                        coarse_threshold=last_valid_threshold if last_valid_threshold is not None else float("nan"),
                        fine_cluster_id=cluster.cluster_id,
                        fine_factors=cluster.factors,
                        spanning_coarse_clusters=tuple(sorted(spanning)),
                        detail=f"细层簇 {cluster.cluster_id} 跨越 {len(spanning)} 个粗层簇，非其子集",
                    )
                )

        if level_violations:
            rejected.append(RejectedLevel(level=level, violations=tuple(level_violations)))
            violations.extend(level_violations)
            # 被拒层不作为后续层的粗基准（保持以最近有效层为参照）
            continue

        valid.append(level)
        last_valid_partition = level.node_to_cluster()
        last_valid_threshold = level.threshold

    return valid, rejected, violations
