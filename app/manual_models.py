"""Shared data and DOM readers for the visible Rewards dashboard and activity lists."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field


REWARDS_BASE = "https://rewards.bing.com"

BALANCE_SELECTORS = [
    "#availablePoints",
    "[data-bi-id='available-points']",
    "#id_rc",
    ":is(header, [role='banner'], #id_rh) .rewards-points",
]
BALANCE_JS = "(selectors = " + json.dumps(BALANCE_SELECTORS) + r""") => {
  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
  const number = text => {
    if (!/^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(text)) return null;
    const amount = Number(text.replaceAll(',', ''));
    return Number.isSafeInteger(amount) ? amount : null;
  };
  for (const selector of selectors) {
    let elements;
    try { elements = document.querySelectorAll(selector); } catch { continue; }
    for (const el of elements) {
      if (!visible(el)) continue;
      const amount = number((el.innerText || '').trim());
      if (amount !== null) return amount;
    }
  }
  const controls = document.querySelectorAll(
    "#id_p[aria-label], #mectrl_main_trigger[aria-label], #id_rh [aria-label], " +
    ":is(header, [role='banner']) :is(button, a, [role='button'])[aria-label]"
  );
  for (const el of controls) {
    if (!visible(el)) continue;
    const label = el.getAttribute('aria-label').trim();
    // "俊雄 张。566 分。查看个人资料" — allow trailing text after the unit.
    const match = label.match(/^.+?[。.]\s*([\d,]+)\s*(?:积分|分|points?)(?![a-z])/i);
    if (match) {
      const amount = number(match[1]);
      if (amount !== null) return amount;
    }
  }
  return null;
}"""

# The 2026 Rewards dashboard is server-rendered: it no longer calls
# /api/getuserinfo, so task state has to be read from the rendered cards.
DOM_CARDS_JS = """
() => {
  // Daily Set cards carry rnoreward=1; the "earn more" cards are ordinary
  // bing.com/search links that open in a new tab and show a +N badge.
  const anchors = Array.from(document.querySelectorAll(
    "a[href*='rnoreward=1'], a[href*='bing.com/search'][target='_blank']"
  ));
  return anchors.map((a) => {
    const text = (a.innerText || '').trim();
    const lines = text.split('\\n').map(s => s.trim()).filter(Boolean);
    const pts = text.match(/\\+(\\d+)/);
    const rect = a.getBoundingClientRect();
    const style = getComputedStyle(a);
    const disabled = a.getAttribute('data-disabled') === 'true'
      || a.getAttribute('aria-disabled') === 'true';
    const complete = lines.some(line => line === '已完成' || line.toLowerCase() === 'completed');
    return {
      title: lines[0] || '',
      description: lines[1] || '',
      points: pts ? parseInt(pts[1], 10) : 0,
      href: a.getAttribute('href') || '',
      disabled, complete,
      visible: rect.width > 2 && rect.height > 2
        && style.display !== 'none' && style.visibility !== 'hidden'
    };
  }).filter(item => item.visible && item.title);
}
"""

# Monthly punch cards live under /earn/quest/... and show "0/5 个任务" progress.
QUEST_CARDS_JS = """
() => Array.from(document.querySelectorAll("a[href*='/earn/quest/']")).map(a => {
  const text = (a.innerText || '').trim();
  const lines = text.split('\\n').map(s => s.trim()).filter(Boolean);
  const pts = text.match(/\\+\\s*(\\d+)/);
  const prog = text.match(/(\\d+)\\s*\\/\\s*(\\d+)\\s*个任务/);
  const title = lines.find(line =>
    !/^到期日期/.test(line) && !/^\\+\\d+$/.test(line) && !/^\\d+\\s*\\/\\s*\\d+/.test(line)
  ) || '';
  return {
    title,
    points: pts ? parseInt(pts[1], 10) : 0,
    href: a.getAttribute('href') || '',
    progress: prog ? parseInt(prog[1], 10) : 0,
    total: prog ? parseInt(prog[2], 10) : 0,
    visible: a.getBoundingClientRect().width > 2
  };
}).filter(item => item.visible && item.title && item.total > 0)
"""

# An unrecognised layout and an explicitly empty list both have zero anchors.
# Only a visible empty-state message on the expected page establishes the latter.
LISTING_STATE_JS = """
([source, hasCards]) => {
  const main = document.querySelector('main, [role="main"]') || document.body;
  if (!main || document.readyState === 'loading' || main.matches('[aria-busy="true"]')
      || Array.from(main.querySelectorAll('[aria-busy="true"]')).some(el => el.getClientRects().length)) {
    return 'loading';
  }
  if (hasCards) return 'ready';
  const daily = /^(?:今日暂无任务|暂无每日任务|今天没有任务|no daily (?:tasks|activities)(?: today)?|no tasks (?:available )?today)[.!。！]?$/i;
  const earn = /^(?:暂无更多活动|目前没有可用活动|暂无可用活动|no (?:more |available )?activities(?: (?:available|right now|at this time))?)[.!。！]?$/i;
  const lines = (main.innerText || '').split(/\\r?\\n/);
  return lines.some(line => (source === 'daily' ? daily : earn).test(line.trim())) ? 'empty' : 'ready';
}
"""


@dataclass
class RewardsTask:
    offer_id: str
    title: str
    task_type: str
    complete: bool
    destination: str = ""
    point_max: int = 0
    daily_set_date: str = ""
    offer_hash: str = ""
    source: str = ""
    hidden: bool = False
    attributes: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return self.offer_id or self.title

    @property
    def is_search(self) -> bool:
        return self.task_type == "search" or "search" in self.offer_id.lower()


@dataclass
class TaskListing:
    tasks: list[RewardsTask]
    error: str = ""
    checked_at: float = field(default_factory=time.time)


@dataclass
class TodayProgress:
    points: int | None
    balance_checked_at: float
    daily: TaskListing
    earn: TaskListing
    balance_source: str = ""
    auto_redeem: str = ""
    orders: int | None = None
    balance_error: str = ""
