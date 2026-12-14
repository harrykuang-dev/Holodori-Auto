from challenge_reward import PRIZES

DAILY_CAP = 20000
MAX_ROUND_HEADROOM = 12800
FINAL_STAGE_HEADROOM = 800


def infer_phased_stage(coins):
    if coins >= DAILY_CAP:
        return 3
    remaining = DAILY_CAP - coins
    if remaining > MAX_ROUND_HEADROOM:
        return 0
    if remaining > FINAL_STAGE_HEADROOM:
        return 1
    return 2


class PhasedStrategy:
    def __init__(self, stage=0, *, adaptive=False):
        if type(stage) is not int or not 0 <= stage <= 3:
            raise ValueError('Invalid saved strategy stage')
        self.stage = stage
        self.adaptive = bool(adaptive)
        self.reset_round()

    @property
    def complete(self):
        return self.stage == 3

    def reset_round(self):
        self.base_cash = None
        self.successes = 0
        self.pending_guess = False
        self.target_wins = None
        self.settling = False

    def start_round(self, base_cash, coins):
        if base_cash not in PRIZES:
            raise ValueError('Unconfirmed initial poker reward')
        if self.base_cash is not None:
            return
        self.base_cash = base_cash
        if self.adaptive:
            self.stage = infer_phased_stage(coins)
            if self.stage == 1:
                candidates = [n for n in range(32) if coins + base_cash * 2**n < DAILY_CAP]
                if candidates:
                    goal = min(6400, max(200, 19800 - coins))
                    self.target_wins = min(candidates, key=lambda n: (abs(base_cash * 2**n - goal), n))
                else:
                    self.stage = 2
                    self.target_wins = None
            else:
                self.target_wins = None
            return
        if self.stage == 1:
            candidates = [n for n in range(32) if coins + base_cash * 2**n < DAILY_CAP]
            if not candidates:
                raise RuntimeError('本局起手奖金已无法保留第三阶段，请手动处理。')
            self.target_wins = min(candidates, key=lambda n: (abs(base_cash * 2**n - 6400), n))

    @property
    def expected_cash(self):
        return None if self.base_cash is None else self.base_cash * 2**self.successes

    def guess_clicked(self):
        if self.base_cash is None:
            raise RuntimeError('尚未确认本局起手奖励，无法安全计数。请从新一局开始。')
        self.pending_guess = True

    def confirm_success(self):
        if self.pending_guess:
            self.successes += 1
            self.pending_guess = False

    def begin_settlement(self, cashout_requested):
        if not self.settling:
            if not cashout_requested:
                self.confirm_success()
            self.settling = True

    def decide(self):
        if self.complete:
            return 'stop'
        if self.base_cash is None:
            raise RuntimeError('尚未确认本局起手奖励。')
        if self.stage == 1 and self.target_wins is not None and self.successes >= self.target_wins:
            return 'cashout'
        return 'challenge'

    def stage_after_credit(self, earned, *, coins=None):
        if self.adaptive:
            total = earned if coins is None else coins
            if total >= DAILY_CAP or self.stage == 2:
                return 3
            return infer_phased_stage(total)
        return min(3, self.stage + 1)
