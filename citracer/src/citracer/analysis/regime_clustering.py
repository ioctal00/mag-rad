from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

Vector = list[float]
Matrix = list[Vector]


@dataclass(frozen=True)
class ClusterFit:
    centers: Matrix
    labels: list[int]
    objective: float
    memberships: Matrix | None = None
    iterations: int = 0


def fit_fuzzy_c_means(
    values: Sequence[Sequence[float]],
    cluster_count: int,
    *,
    fuzzifier: float = 2.0,
    seed: int = 0,
    max_iterations: int = 300,
    tolerance: float = 1e-7,
) -> ClusterFit:
    matrix = validate_matrix(values, cluster_count)
    if fuzzifier <= 1:
        raise ValueError("fuzzifier must be greater than one")
    rng = random.Random(seed)
    memberships = [random_memberships(cluster_count, rng) for _ in matrix]
    centers: Matrix = []
    iteration = 0
    for _iteration in range(1, max_iterations + 1):
        iteration = _iteration
        centers = fuzzy_centers(matrix, memberships, fuzzifier)
        updated = [
            memberships_for_distances(
                [squared_distance(row, center) for center in centers], fuzzifier
            )
            for row in matrix
        ]
        change = max(
            abs(updated[row][cluster] - memberships[row][cluster])
            for row in range(len(matrix))
            for cluster in range(cluster_count)
        )
        memberships = updated
        if change <= tolerance:
            break
    labels = [max(range(cluster_count), key=row.__getitem__) for row in memberships]
    objective = sum(
        memberships[row_index][cluster] ** fuzzifier * squared_distance(row, centers[cluster])
        for row_index, row in enumerate(matrix)
        for cluster in range(cluster_count)
    )
    return ClusterFit(
        centers=centers,
        labels=labels,
        objective=objective,
        memberships=memberships,
        iterations=iteration,
    )


def project_fuzzy_memberships(
    values: Sequence[Sequence[float]],
    centers: Sequence[Sequence[float]],
    *,
    fuzzifier: float = 2.0,
) -> Matrix:
    """Project observations onto fixed FCM centers without refitting the model."""
    matrix = validate_matrix(values, 1)
    center_matrix = validate_matrix(centers, 1)
    if fuzzifier <= 1:
        raise ValueError("fuzzifier must be greater than one")
    if len(matrix[0]) != len(center_matrix[0]):
        raise ValueError("values and centers must have equal width")
    return [
        memberships_for_distances(
            [squared_distance(row, center) for center in center_matrix], fuzzifier
        )
        for row in matrix
    ]


def fit_kmeans(
    values: Sequence[Sequence[float]],
    cluster_count: int,
    *,
    seed: int = 0,
    max_iterations: int = 300,
) -> ClusterFit:
    matrix = validate_matrix(values, cluster_count)
    rng = random.Random(seed)
    centers = kmeans_plus_plus(matrix, cluster_count, rng)
    labels = [-1] * len(matrix)
    iteration = 0
    for _iteration in range(1, max_iterations + 1):
        iteration = _iteration
        updated = [nearest_center(row, centers) for row in matrix]
        if updated == labels:
            break
        labels = updated
        centers = arithmetic_centers(matrix, labels, cluster_count, rng)
    objective = sum(
        squared_distance(row, centers[labels[index]]) for index, row in enumerate(matrix)
    )
    return ClusterFit(
        centers=centers,
        labels=labels,
        objective=objective,
        iterations=iteration,
    )


def fuzzy_partition_coefficient(memberships: Sequence[Sequence[float]]) -> float:
    return sum(value * value for row in memberships for value in row) / len(memberships)


def fuzzy_partition_entropy(memberships: Sequence[Sequence[float]]) -> float:
    return -sum(value * math.log(value) for row in memberships for value in row if value > 0) / len(
        memberships
    )


def xie_beni_index(fit: ClusterFit, sample_count: int) -> float | None:
    if len(fit.centers) < 2:
        return None
    minimum = min(
        squared_distance(left, right)
        for index, left in enumerate(fit.centers)
        for right in fit.centers[index + 1 :]
    )
    if minimum <= 1e-15:
        return None
    return fit.objective / (sample_count * minimum)


def silhouette_score(values: Sequence[Sequence[float]], labels: Sequence[int]) -> float:
    matrix = [list(map(float, row)) for row in values]
    if len(matrix) != len(labels):
        raise ValueError("labels and values must have equal length")
    members: dict[int, list[int]] = {}
    for index, label in enumerate(labels):
        members.setdefault(int(label), []).append(index)
    if len(members) < 2:
        return 0.0
    distances = [[math.sqrt(squared_distance(left, right)) for right in matrix] for left in matrix]
    scores = []
    for index, label in enumerate(labels):
        own = members[int(label)]
        if len(own) == 1:
            scores.append(0.0)
            continue
        within = sum(distances[index][other] for other in own if other != index) / (len(own) - 1)
        nearest = min(
            sum(distances[index][other] for other in group) / len(group)
            for other_label, group in members.items()
            if other_label != int(label)
        )
        denominator = max(within, nearest)
        scores.append((nearest - within) / denominator if denominator else 0.0)
    return sum(scores) / len(scores)


def adjusted_rand_index(left: Sequence[int], right: Sequence[int]) -> float:
    if len(left) != len(right):
        raise ValueError("label sequences must have equal length")
    if len(left) < 2:
        return 1.0
    rows = Counter(map(int, left))
    columns = Counter(map(int, right))
    cells = Counter(zip(map(int, left), map(int, right), strict=True))
    pair_total = choose_two(len(left))
    row_pairs = sum(choose_two(value) for value in rows.values())
    column_pairs = sum(choose_two(value) for value in columns.values())
    cell_pairs = sum(choose_two(value) for value in cells.values())
    expected = row_pairs * column_pairs / pair_total
    maximum = (row_pairs + column_pairs) / 2
    denominator = maximum - expected
    return (cell_pairs - expected) / denominator if denominator else 1.0


def mean_pairwise_ari(label_sets: Sequence[Sequence[int]]) -> float:
    pairs = [
        adjusted_rand_index(left, right)
        for index, left in enumerate(label_sets)
        for right in label_sets[index + 1 :]
    ]
    return sum(pairs) / len(pairs) if pairs else 1.0


def normalized_mutual_information(left: Sequence[object], right: Sequence[object]) -> float:
    if len(left) != len(right):
        raise ValueError("label sequences must have equal length")
    if not left:
        return 0.0
    left_counts = Counter(left)
    right_counts = Counter(right)
    joint_counts = Counter(zip(left, right, strict=True))
    total = len(left)
    mutual_information = sum(
        count
        / total
        * math.log((count * total) / (left_counts[left_value] * right_counts[right_value]))
        for (left_value, right_value), count in joint_counts.items()
    )
    left_entropy = -sum(count / total * math.log(count / total) for count in left_counts.values())
    right_entropy = -sum(count / total * math.log(count / total) for count in right_counts.values())
    denominator = math.sqrt(left_entropy * right_entropy)
    return mutual_information / denominator if denominator else 0.0


def standardize(values: Sequence[Sequence[float]]) -> tuple[Matrix, Vector, Vector]:
    matrix = validate_matrix(values, 1)
    column_count = len(matrix[0])
    centers = [sum(row[column] for row in matrix) / len(matrix) for column in range(column_count)]
    scales = []
    for column, center in enumerate(centers):
        variance = sum((row[column] - center) ** 2 for row in matrix) / len(matrix)
        scale = math.sqrt(variance)
        scales.append(scale if scale > 1e-12 else 1.0)
    standardized = [
        [(row[column] - centers[column]) / scales[column] for column in range(column_count)]
        for row in matrix
    ]
    return standardized, centers, scales


def validate_matrix(values: Sequence[Sequence[float]], cluster_count: int) -> Matrix:
    matrix = [list(map(float, row)) for row in values]
    if not matrix:
        raise ValueError("values must not be empty")
    width = len(matrix[0])
    if width == 0 or any(len(row) != width for row in matrix):
        raise ValueError("values must be a rectangular matrix")
    if any(not math.isfinite(value) for row in matrix for value in row):
        raise ValueError("values must be finite")
    if not 1 <= cluster_count <= len(matrix):
        raise ValueError("invalid cluster count")
    return matrix


def random_memberships(cluster_count: int, rng: random.Random) -> Vector:
    values = [rng.random() + 1e-12 for _ in range(cluster_count)]
    total = sum(values)
    return [value / total for value in values]


def fuzzy_centers(matrix: Matrix, memberships: Matrix, fuzzifier: float) -> Matrix:
    cluster_count = len(memberships[0])
    width = len(matrix[0])
    centers = []
    for cluster in range(cluster_count):
        weights = [row[cluster] ** fuzzifier for row in memberships]
        total = sum(weights)
        centers.append(
            [
                sum(weight * matrix[index][column] for index, weight in enumerate(weights)) / total
                for column in range(width)
            ]
        )
    return centers


def memberships_for_distances(distances: Sequence[float], fuzzifier: float) -> Vector:
    zeroes = [index for index, distance in enumerate(distances) if distance <= 1e-20]
    if zeroes:
        share = 1.0 / len(zeroes)
        return [share if index in zeroes else 0.0 for index in range(len(distances))]
    exponent = 1.0 / (fuzzifier - 1.0)
    return [
        1.0 / sum((distance / other) ** exponent for other in distances) for distance in distances
    ]


def kmeans_plus_plus(matrix: Matrix, cluster_count: int, rng: random.Random) -> Matrix:
    centers = [list(rng.choice(matrix))]
    while len(centers) < cluster_count:
        weights = [min(squared_distance(row, center) for center in centers) for row in matrix]
        total = sum(weights)
        if total <= 1e-15:
            candidates = [row for row in matrix if row not in centers]
            centers.append(list(rng.choice(candidates or matrix)))
            continue
        marker = rng.random() * total
        cumulative = 0.0
        selected = matrix[-1]
        for row, weight in zip(matrix, weights, strict=True):
            cumulative += weight
            if cumulative >= marker:
                selected = row
                break
        centers.append(list(selected))
    return centers


def nearest_center(row: Sequence[float], centers: Matrix) -> int:
    return min(range(len(centers)), key=lambda index: squared_distance(row, centers[index]))


def arithmetic_centers(
    matrix: Matrix,
    labels: Sequence[int],
    cluster_count: int,
    rng: random.Random,
) -> Matrix:
    width = len(matrix[0])
    groups = [[] for _ in range(cluster_count)]
    for row, label in zip(matrix, labels, strict=True):
        groups[label].append(row)
    centers = []
    for group in groups:
        if not group:
            centers.append(list(rng.choice(matrix)))
        else:
            centers.append(
                [sum(row[column] for row in group) / len(group) for column in range(width)]
            )
    return centers


def squared_distance(left: Sequence[float], right: Sequence[float]) -> float:
    return sum((a - b) ** 2 for a, b in zip(left, right, strict=True))


def choose_two(value: int) -> int:
    return value * (value - 1) // 2
