"""Repository for the users table — upsert on login, never allows role self-escalation."""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.user_models import User


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class UserRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_firebase_uid(self, firebase_uid: str) -> Optional[User]:
        stmt = select(User).where(User.firebase_uid == firebase_uid)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_or_create(
        self,
        firebase_uid: str,
        phone_number: str,
    ) -> tuple[User, bool]:
        """
        Returns (user, is_new). Creates a farmer-role user on first login;
        updates last_login_at on every subsequent login.
        Role is never changed here — only privileged admin endpoints may do that.
        """
        user = await self.get_by_firebase_uid(firebase_uid)
        if user:
            user.last_login_at = _utc_now()
            await self.session.flush()
            return user, False

        now = _utc_now()
        user = User(
            firebase_uid=firebase_uid,
            phone_number=phone_number,
            role="farmer",
            status="active",
            created_at=now,
            updated_at=now,
            last_login_at=now,
        )
        self.session.add(user)
        await self.session.flush()
        return user, True
