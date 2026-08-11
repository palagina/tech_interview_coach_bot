from dodopayments import AsyncDodoPayments

from bot.config import get_settings

settings = get_settings()


async def create_checkout_url(
    telegram_id: int,
    display_name: str,
    product_id: str,
) -> str:
    """Create a Dodo Payments hosted checkout URL for a subscription plan.

    The checkout page is hosted by Dodo and collects the customer's payment
    details (card / Apple Pay / Google Pay) and real billing address.  We pass
    a synthetic email derived from the Telegram ID so Dodo can create a customer
    record; the actual email will be confirmed on the checkout page.
    """
    async with AsyncDodoPayments(
        bearer_token=settings.dodo_api_key,
        environment=settings.dodo_mode,
    ) as client:
        result = await client.subscriptions.create(
            billing={"country": "US"},
            customer={
                "email": f"tg{telegram_id}@users.telegram.org",
                "name": display_name or f"User {telegram_id}",
            },
            product_id=product_id,
            quantity=1,
            payment_link=True,
            return_url=settings.dodo_return_url,
            metadata={"telegram_user_id": str(telegram_id)},
        )
    return result.payment_link
