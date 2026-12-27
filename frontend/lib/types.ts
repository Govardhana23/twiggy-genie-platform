// Shared API types for the Twiggy Genie backend.
// These mirror the JSON returned by /api/meta, /api/auth/*, /api/chat, /api/orders, etc.

export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";

export interface User {
  id: string;
  email: string;
  name: string | null;
  diet: Diet | string;
  allergens: string[];
  city: string;
  address: string;
  lat: number;
  lng: number;
  budget: number | null;
  is_eval: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface CartSummary {
  item_count: number;
  total: number;
  valid: boolean;
}

export interface MeResponse extends User {
  user: User;
  cart_summary: CartSummary;
}

export interface ToolInfo {
  name: string;
  summary: string;
}

export interface Meta {
  name: string;
  version: string;
  description: string;
  tools: ToolInfo[];
  rest_tool_endpoints: Record<string, string>;
  mcp: {
    url: string;
    transport: string;
    stateless: boolean;
    auth: string;
    tool_names: string[];
  };
  policies: {
    high_value_threshold_inr: number;
    confirmation_ttl_seconds: number;
    simulator_step_seconds: number;
    max_line_quantity: number;
    max_cart_quantity: number;
    delivery_fee: number;
    tax: number;
    currency: string;
  };
  catalog: {
    cities: string[];
    cuisines: string[];
    allergens: string[];
    diets: string[];
  };
  eval_token_endpoint: string;
}

export interface AuthResponse {
  token: string;
  token_type: string;
  expires_in_minutes?: number;
  user: User;
}

export interface EvalTokenResponse extends AuthResponse {
  mcp_url: string;
}

export interface ToolErrorDetail {
  code?: string;
  message?: string;
  details?: Record<string, unknown>;
}

export interface Trace {
  step?: number;
  tool: string;
  arguments?: Record<string, unknown>;
  ok: boolean;
  duration_ms?: number;
  result?: unknown;
  error?: ToolErrorDetail | string | null;
  summary?: string;
  channel?: string;
}

export interface OptionItem {
  index?: number;
  type?: string;
  dish_id?: string;
  name?: string;
  label?: string;
  text?: string;
  price?: number;
  rating?: number | null;
  veg_type?: string | null;
  jain_friendly?: boolean;
  spice_level?: number | null;
  eta_minutes?: number | null;
  restaurant_id?: string;
  restaurant_name?: string;
  quantity?: number;
}

export interface PreviewItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
}

export interface Pending {
  type: string;
  confirmation_id?: string;
  total?: number;
  subtotal?: number;
  item_count?: number;
  eta_minutes?: number;
  restaurant_id?: string;
  restaurant_name?: string;
  delivery_address?: string;
  delivery_city?: string;
  expires_at?: string;
  expires_in_seconds?: number;
  requires_high_value_confirmation?: boolean;
  above_high_value_threshold?: boolean;
  above_budget?: boolean;
  high_value_threshold?: number;
  budget?: number | null;
  items?: PreviewItem[];
  reasked?: boolean;
  options?: OptionItem[];
  question?: string;
  reason?: string;
  [key: string]: unknown;
}

export interface ConfirmationInfo {
  confirmation_id?: string;
  order_id?: string;
  status?: string;
  total?: number;
  expires_at?: string;
  requires_high_value_confirmation?: boolean;
  ask_again?: boolean;
  above_high_value_threshold?: boolean;
  above_budget?: boolean;
}

export interface SafetyInfo {
  blocked?: boolean;
  conflict_allergens?: string[];
  conflict_diets?: string[];
  [key: string]: unknown;
}

export interface OrderItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  price?: number;
  line_total: number;
  veg_type?: string;
  jain_friendly?: boolean;
  spice_level?: number;
  prep_minutes?: number;
  allergens?: string[];
}

export interface TimelineEvent {
  status: string;
  label: string;
  message: string;
  at: string | null;
}

export interface Order {
  id?: string;
  order_id: string;
  restaurant_id: string;
  restaurant?: {
    id: string;
    name: string;
    city?: string;
    cuisine?: string;
    description?: string;
    open_hours?: string;
    is_open?: boolean;
  };
  restaurant_name: string;
  status: string;
  status_label?: string;
  items: OrderItem[];
  item_count: number;
  subtotal: number;
  item_subtotal?: number;
  delivery_fee: number;
  tax: number;
  total: number;
  currency?: string;
  eta_minutes: number;
  delivery_address: string;
  address?: string;
  placed_at: string | null;
  updated_at?: string | null;
  cancelled_at?: string | null;
  delivered_at?: string | null;
  cancellation_reason?: string | null;
  cancellable?: boolean;
  high_value_acknowledged?: boolean;
  progress_percent?: number;
  timeline: TimelineEvent[];
  events?: TimelineEvent[];
  confirmation_id?: string;
  simulation?: {
    stage_seconds?: number;
    stages?: string[];
    estimated_delivery_at?: string | null;
    estimated_delivery_minutes?: number;
    note?: string;
  };
  message?: string;
  order?: Order;
}

export interface OrdersResponse {
  orders: Order[];
  count: number;
}

export interface ChatResponse {
  reply: string;
  intent: string;
  stage: string;
  pending: Pending | null;
  options: OptionItem[];
  traces: Trace[];
  requires_confirmation: boolean;
  requires_high_value_confirmation: boolean;
  confirmation: ConfirmationInfo | null;
  order: Order | null;
  safety: SafetyInfo | null;
  session_id: string;
  message_id: string;
}

export interface MessageMeta {
  intent?: string;
  stage?: string;
  pending?: Pending | null;
  options?: OptionItem[];
  requires_confirmation?: boolean;
  requires_high_value_confirmation?: boolean;
  confirmation?: ConfirmationInfo | null;
  order?: { order_id?: string; status?: string; total?: number } | null;
  safety?: SafetyInfo | null;
}

export interface ChatMessageRecord {
  id: string;
  role: "user" | "assistant" | string;
  content: string;
  traces: Trace[];
  meta: MessageMeta;
  created_at: string;
}

export interface ChatSessionSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ChatSessionDetail extends ChatSessionSummary {
  messages: ChatMessageRecord[];
}

export interface CartItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  price?: number;
  line_total: number;
  veg_type?: string;
  jain_friendly?: boolean;
  spice_level?: number;
  allergens?: string[];
  prep_minutes?: number;
  rating?: number;
  allowed?: boolean;
  orderable?: boolean;
  blocked_reasons?: { code: string; message: string }[];
  availability_reasons?: { code: string; message: string }[];
}

export interface CartWarning {
  dish_id?: string;
  code?: string;
  message?: string;
  reasons?: { code: string; message: string }[];
}

export interface CartSnapshot {
  cart_id?: string;
  revision?: number;
  restaurant_id?: string | null;
  restaurant?: {
    id: string;
    name: string;
    city?: string;
    cuisine?: string;
    rating?: number;
    is_open?: boolean;
    description?: string;
    open_hours?: string;
  } | null;
  items: CartItem[];
  item_count: number;
  line_count?: number;
  subtotal: number;
  total: number;
  delivery_fee: number;
  tax: number;
  currency?: string;
  eta_minutes: number | null;
  distance_km?: number | null;
  delivery_address: string;
  valid: boolean;
  is_empty: boolean;
  warnings: CartWarning[];
  message?: string;
  cart?: CartSnapshot;
}

export interface ApiTokenRecord {
  id: string;
  name: string;
  kind: string;
  created_at?: string;
  expires_at?: string;
  revoked_at?: string | null;
  revoked: boolean;
}

export interface CreatedToken {
  token: string;
  token_type: string;
  token_id: string;
  name: string;
  expires_at?: string;
  mcp_url: string;
}
