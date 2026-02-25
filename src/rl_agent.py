import random

class SimpleBanditAgent:
    """A tiny epsilon-greedy bandit used to adapt position sizing.
    Stores simple value estimates in memory. This is intentionally lightweight
    so it can run without external dependencies. Values are persisted by the
    storage layer if desired in future.
    """
    def __init__(self, arms=None, epsilon=0.1):
        self.arms = arms or ['small', 'medium', 'large']
        self.epsilon = epsilon
        self.counts = {a: 1 for a in self.arms}
        self.values = {a: 0.0 for a in self.arms}

    def select(self):
        if random.random() < self.epsilon:
            return random.choice(self.arms)
        # choose best
        best = max(self.arms, key=lambda a: self.values.get(a, 0))
        return best

    def update(self, arm, reward):
        self.counts[arm] = self.counts.get(arm, 0) + 1
        n = self.counts[arm]
        value = self.values.get(arm, 0.0)
        # incremental update
        self.values[arm] = value + (reward - value) / n

    def suggested_multiplier(self, arm):
        if arm == 'small':
            return 0.5
        if arm == 'medium':
            return 1.0
        return 1.5
