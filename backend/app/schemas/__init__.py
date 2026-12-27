"""Pydantic request/response schemas for HTTP and MCP tool inputs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolInput(BaseModel):
    """Tool inputs tolerate unknown aliases from generic MCP clients."""

    model_config = ConfigDict(extra="ignore")


# ---------------------------------------------------------------------------
# Auth / profile
# ---------------------------------------------------------------------------
class ProfileFields(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, max_length=120)
    diet: str | None = None
    allergens: list[str] | None = None
    city: str | None = None
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = None
    lng: float | None = None
    budget: int | None = Field(default=None, ge=1, le=1_000_000)


class SignupRequest(ProfileFields):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(StrictModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class EvalTokenRequest(ProfileFields):
    """Every field is optional; each call creates a fresh isolated test user."""

    email: EmailStr | None = None


class ProfileUpdateRequest(ProfileFields):
    pass


class TokenCreateRequest(StrictModel):
    name: str | None = Field(default=None, max_length=120)


# ---------------------------------------------------------------------------
# Catalog tools
# ---------------------------------------------------------------------------
class SearchRestaurantsInput(ToolInput):
    city: str | None = None
    query: str | None = Field(default=None, max_length=160)
    cuisine: str | None = Field(default=None, max_length=64)
    dish_query: str | None = Field(default=None, max_length=160)
    veg: bool | None = None
    jain: bool | None = None
    diet: str | None = None
    max_price: float | None = None
    min_price: float | None = None
    max_total: float | None = None
    max_eta: float | None = None
    max_delivery_minutes: float | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    min_rating: float | None = None
    exclude_allergens: list[str] | None = None
    allergen_free: list[str] | None = None
    restaurant_id: str | None = None
    open_only: bool = True
    limit: int = 8
    sort_by: Literal["rating", "price", "eta", "spice", "relevance"] = "rating"


class GetMenuInput(ToolInput):
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    only_allowed: bool = False
    include_blocked: bool = True


class AddToCartInput(ToolInput):
    dish_id: str | None = None
    quantity: int | None = 1
    set_quantity: int | None = None
    replace_cart: bool = False
    replace_id: str | None = None
    max_total: float | None = None
    exclude_allergens: list[str] | None = None
    diet: str | None = None


class ViewCartInput(ToolInput):
    pass


class PreviewOrderInput(ToolInput):
    pass


class PlaceOrderInput(ToolInput):
    confirmation_id: str | None = None
    acknowledge_high_value: bool = False
    confirm_high_value: bool = False
    reconfirmed: bool = False
    user_confirmed: bool | None = None


class TrackOrderInput(ToolInput):
    order_id: str | None = None


class CancelOrderInput(ToolInput):
    order_id: str | None = None
    reason: str | None = Field(default=None, max_length=200)


# ---------------------------------------------------------------------------
# REST cart wrappers
# ---------------------------------------------------------------------------
class CartAddRequest(StrictModel):
    dish_id: str
    quantity: int = Field(default=1, ge=0, le=20)
    replace_cart: bool = False
    max_total: float | None = None


class CartUpdateRequest(StrictModel):
    quantity: int = Field(ge=0, le=20)


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------
class ChatRequest(StrictModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)
    stream: bool = False

    @field_validator("message")
    @classmethod
    def _strip_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message must not be blank")
        return value


class ClearCartRequest(ToolInput):
    pass


# REST alias inputs (e.g. /api/search_restaurants) use the same tool schemas.
EndpointBody = dict[str, Any]
