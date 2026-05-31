"""Rate limiter with random cooldown for anti-detection.

Implements the user's requirement: random cooldown every random 1-5 posts scraped
so it doesn't hit Facebook's movement detector.
"""

from __future__ import annotations

import asyncio
import logging
import random

log = logging.getLogger(__name__)


class RateLimiter:
    """Random batch cooldown system to mimic human browsing behavior.
    
    After scraping a random number of posts (between min_batch and max_batch),
    pauses for a random duration (between min_delay and max_delay) with ±25% jitter.
    """

    def __init__(
        self,
        min_batch: int = 1,
        max_batch: int = 5,
        min_delay: float = 3.0,
        max_delay: float = 15.0,
    ):
        self.min_batch = max(1, min_batch)
        self.max_batch = max(self.min_batch, max_batch)
        self.min_delay = max(0.5, min_delay)
        self.max_delay = max(self.min_delay, max_delay)
        
        # Initialize first batch target
        self._posts_in_current_batch = 0
        self._batch_target = self._new_batch_target()
        self._total_cooldowns = 0
        self._total_cooldown_time = 0.0
        
        log.info(
            f"⏱️  Rate limiter initialized: cooldown every {self.min_batch}-{self.max_batch} posts, "
            f"delay {self.min_delay}-{self.max_delay}s"
        )

    def _new_batch_target(self) -> int:
        """Generate a new random batch size target."""
        return random.randint(self.min_batch, self.max_batch)

    async def on_post_scraped(self) -> None:
        """Call this after each post is successfully scraped.
        
        Will automatically trigger a cooldown when the random batch target is reached.
        """
        self._posts_in_current_batch += 1
        
        if self._posts_in_current_batch >= self._batch_target:
            await self._cooldown()

    async def _cooldown(self) -> None:
        """Execute a random cooldown period."""
        # Calculate delay with ±25% jitter (from forage's pattern)
        base_delay = random.uniform(self.min_delay, self.max_delay)
        jitter = base_delay * random.uniform(-0.25, 0.25)
        actual_delay = max(0.5, base_delay + jitter)
        
        self._total_cooldowns += 1
        self._total_cooldown_time += actual_delay
        
        log.info(
            f"🛑 Cooldown #{self._total_cooldowns}: pausing {actual_delay:.1f}s "
            f"after {self._posts_in_current_batch} posts "
            f"(next batch: {self._batch_target} posts)"
        )
        
        await asyncio.sleep(actual_delay)
        
        # Reset for next batch
        self._posts_in_current_batch = 0
        self._batch_target = self._new_batch_target()
        
        log.info(f"✅ Cooldown complete. Next cooldown after {self._batch_target} posts.")

    async def pagination_delay(self) -> None:
        """Small delay between pagination requests (non-cooldown).
        
        This is the per-request delay, separate from the batch cooldown.
        Uses a smaller random range to avoid being too slow.
        """
        delay = random.uniform(1.0, 2.5)
        await asyncio.sleep(delay)

    async def media_delay(self) -> None:
        """Small delay between media download requests."""
        delay = random.uniform(0.3, 0.8)
        await asyncio.sleep(delay)

    def get_stats(self) -> dict:
        """Return rate limiter statistics."""
        return {
            "total_cooldowns": self._total_cooldowns,
            "total_cooldown_time_seconds": round(self._total_cooldown_time, 1),
            "current_batch_progress": f"{self._posts_in_current_batch}/{self._batch_target}",
        }
