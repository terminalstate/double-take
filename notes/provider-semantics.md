# Provider semantics that decide whether a repeated request moves money twice

Research date: 2026-10-06. Scope: only the rules a local fake needs to decide "replay, reject, or create a second
money movement". Sources are official docs and official OpenAPI files; secondary sources are labelled.

**How quotes were taken (read before relying on them).**
- `[spec]`: copied byte-for-byte from the provider's own OpenAPI file on GitHub (PayPal `paypal/paypal-rest-api-specifications`,
  Square `square/connect-api-specification`, Adyen `Adyen/adyen-openapi`, Paddle `PaddleHQ/paddle-openapi`, Coinbase
  `coinbase/cdp-sdk/openapi.yaml`). These are exact.
- `[page]`: taken from the rendered doc page through a fetch tool that extracts text with a small model. Where it mattered,
  the quote was requested twice and only consistent text was kept, but small wording drift is possible. One known case of
  drift is noted (Paddle charge limit: the error template says `%d` and the number 20 appears only in the example JSON).
- **NOT DOCUMENTED** = I looked in the primary docs listed and found nothing. Run both variants for these.
- "Inferred" = follows from documented behaviour but is not stated in so many words.

## Summary table

| Provider | Key mechanism | Retention | Same key, different body | Capture twice | Refund over remaining | Duplicate merchant refs enforced? |
|---|---|---|---|---|---|---|
| PayPal | `PayPal-Request-Id` header, optional (Orders: max 108 chars) | Orders: 6 h (up to 72 h on request); Subscriptions: 72 h; Refund: "up to 45 days" (example); Invoicing: no header | NOT DOCUMENTED | 422 `ORDER_ALREADY_CAPTURED` (Orders); with the same Request-Id: 200 + original capture | 422 `REFUND_AMOUNT_EXCEEDED` (sync) | `invoice_id`: yes by default, 422 `DUPLICATE_INVOICE_ID` (account setting) |
| Square | `idempotency_key` body field; required for CreatePayment, RefundPayment, PayOrder; optional for links, invoices, orders; none on CompletePayment | NOT DOCUMENTED | 400, `IDEMPOTENCY_KEY_REUSED` | NOT DOCUMENTED for CompletePayment on COMPLETED; enum has `DELAYED_TRANSACTION_CAPTURED` | sync `REFUND_AMOUNT_INVALID`; also `REFUND_ALREADY_PENDING`; max 20 refunds/payment | `invoice_number` "unique within a location" (error NOT DOCUMENTED); `reference_id` informational |
| Adyen | `Idempotency-Key` header, max 64 chars, all POST | "7 to 14 days", per company account, per region | NOT DOCUMENTED | auto-captured payment: "does not result in double charges"; otherwise async CAPTURE webhook | accepted (201 `received`), then REFUND webhook `success:false` (async) | No: `reference` "strongly recommend" unique |
| Razorpay | No general header. `X-Payout-Idempotency` = RazorpayX payouts only. Refund `receipt` and Order `receipt` "treated as an idempotency key" (both optional) | NOT DOCUMENTED | n/a (dup `receipt` is rejected, not replayed) | 400 "...order is already paid..." / "Payment is not in authorized state." | 400 "The refund amount provided is greater than amount captured." (sync) | Yes: order `receipt`, refund `receipt` (per payment), payment-link `reference_id`; all optional |
| Paddle | None (0 mentions of "idempot" in the official OpenAPI) | n/a | n/a | n/a (no capture endpoint) | 400 `adjustment_amount_above_remaining_allowed` / `adjustment_total_amount_above_remaining_allowed`; 400 `adjustment_pending_refund_request` while a refund awaits approval | No merchant reference |
| Coinbase CDP v2 | `X-Idempotency-Key` header, optional, UUID v4 | rolling 24 h | 422 `idempotency_error` | n/a | n/a | n/a |

---

## 1. PayPal REST

### A. Idempotency (`PayPal-Request-Id`)

| Rule | Quote | URL |
|---|---|---|
| Support varies per API | "Not all APIs support this header. To determine whether your API supports it and for information about how long the server stores the ID, see the reference for your API." `[page]` | https://developer.paypal.com/reference/guidelines/idempotency/ |
| Repeat with same id returns the previous result | "When you include a previously specified `PayPal-Request-Id` header in a request, PayPal returns the latest status of the previous request that used that same header." `[page]` | same |
| Concurrent duplicates | "When you send two simultaneous API requests with same `PayPal-Request-Id` header, PayPal processes the first request and might fail the second request." `[page]` | same |
| Scope: per request and per call type | "The `PayPal-Request-Id` header value must be unique for both each request and an API call type." `[page]` | same |
| Format (general page) | "...use the UUID standard for the `PayPal-Request-Id` header value because it meets the 38 single-byte character limit." `[page]` | same |
| Orders v2 create/authorize/capture: retention and length | "The server stores keys for 6 hours. The API callers can request the times to up to 72 hours by speaking to their Account Manager. It is mandatory for all single-step create order calls (E.g. Create Order Request with payment source information like Card, PayPal.vault_id, PayPal.billing_agreement_id, etc)." schema `minLength: 1, maxLength: 108` `[spec]` | https://raw.githubusercontent.com/paypal/paypal-rest-api-specifications/main/openapi/checkout_orders_v2.json (v2.32), params of POST `/v2/checkout/orders`, `/{id}/authorize`, `/{id}/capture` |
| Note: the rendered create-order page shows `1 <= length <= 10000` and no retention text; the spec (above) is newer/more specific. Treat 108 as the limit. | "A unique ID identifying the request header for idempotency purposes." `[page]` | https://developer.paypal.com/api/orders/v2/orders-create |
| Orders: replay status code | create 200: "A successful response to an idempotent request returns the HTTP `200 OK` status code with a JSON response body that shows order details." capture 201: "A successful response to a non-idempotent request returns the HTTP `201 Created` status code ... If a duplicate response is retried, returns the HTTP `200 OK` status code." `[spec]` | checkout_orders_v2.json |
| Orders: request in progress | 409 `PREVIOUS_REQUEST_IN_PROGRESS`: "A previous request on this resource is currently in progress. Please wait for some time and try again." `[page]` | https://developer.paypal.com/api/rest/reference/orders/v2/errors/ |
| Orders: key required for payment-source orders | 400 `PAYPAL_REQUEST_ID_REQUIRED`: "A PayPal-Request-Id is required if you are trying to process payment for an Order." `[page]` | same |
| Payments v2 (refund, auth capture, void, reauthorize): header exists, no retention in spec | "A unique ID identifying the request header for idempotency purposes." `maxLength: 10000` `[spec]` | https://raw.githubusercontent.com/paypal/paypal-rest-api-specifications/main/openapi/payments_payment_v2.json (v2.12) |
| Refund retention (stated as an example) | "The user can make the call again with the same ID in the `PayPal-Request-Id` header for up to 45 days." `[page]` | https://developer.paypal.com/api/rest/requests/ |
| Payments v2 in progress | 409 `PREVIOUS_REQUEST_IN_PROGRESS`: "A previous request on this resource is currently in progress. Please wait for some time and try again. It is best to space out the initial and the subsequent request(s) to avoid receiving this error." `[spec]` | payments_payment_v2.json (refund, auth capture, void) |
| Subscriptions v1 create: retention | "The server stores keys for 72 hours." `[spec]` | https://raw.githubusercontent.com/paypal/paypal-rest-api-specifications/main/openapi/billing_subscriptions_v1.json (POST `/v1/billing/subscriptions`, `/v1/billing/plans`, `/subscriptions/{id}/capture`) |
| Invoicing v2: no header | `invoicing_v2.json` (v2.6) declares no `PayPal-Request-Id` on any operation (0 occurrences). `[spec]` | https://raw.githubusercontent.com/paypal/paypal-rest-api-specifications/main/openapi/invoicing_v2.json |
| Same id + different body | **NOT DOCUMENTED** (general page and specs are silent). | |
| Repeat-status mismatch | General page example shows `201 Created` for the replay; Orders spec says replay = 200. Model both, default 200 for Orders. `[page]` | https://developer.paypal.com/api/rest/reference/idempotency |

### B. Natural guards (no key)

| Rule | Quote | URL |
|---|---|---|
| Capture a captured order | 422 `ORDER_ALREADY_CAPTURED`: "The PayPal order is already in the 'captured' state: The payment is complete, and funds have settled into the merchant's PayPal account. No new captures can be created on the given order." Cause also lists: "Duplicate request due to missing API response record: The merchant did not record an API success response on the initial capture call and made the same request again." `[page]` | https://developer.paypal.com/api/rest/troubleshooting/rest_unprocessable_entity |
| Authorize twice | 422 `ORDER_ALREADY_AUTHORIZED`: "Order already authorized. If 'intent=AUTHORIZE' only one authorization per order is allowed." `[page]` | https://developer.paypal.com/api/rest/reference/orders/v2/errors/ |
| Authorize a voided/completed order | 422 `ORDER_COMPLETED_OR_VOIDED`: "Order is voided or completed and hence cannot be authorized." `[page]` | same |
| Capture an authorization (Payments v2): partial captures allowed up to the authorized amount | `final_capture`: "Indicates whether you can make additional captures against the authorized payment." 422 `MAX_CAPTURE_AMOUNT_EXCEEDED`: "Capture amount specified exceeded allowable limit. You can only capture up to the original authorization amount." `[spec]` | payments_payment_v2.json |
| Void after capture | 422 `PREVIOUSLY_CAPTURED`: "Authorization has been previously captured and cannot be voided." `[spec]` | same |
| Refund: partial allowed; empty body = remaining amount | "For a full refund, include an empty payload in the JSON request body. For a partial refund, include an <code>amount</code> object" ; amount: "If amount is not specified, an amount equal to <code>captured amount - previous refunds</code> is refunded." `[spec]` | payments_payment_v2.json, POST `/v2/payments/captures/{capture_id}/refund` |
| Refund over remaining: sync error | 422 `REFUND_AMOUNT_EXCEEDED`: "The refund amount must be less than or equal to the capture amount that has not yet been refunded." `[spec]` | same |
| Multiple partial refunds until exhausted | "Each refunds succeeds until limit" (testing table, partial refunds) `[page]` | https://developer.paypal.com/checkout/refund-payment |
| Refund of a fully refunded capture with empty body | **NOT DOCUMENTED** (no `CAPTURE_FULLY_REFUNDED` in spec or troubleshooting page; in practice an error is expected). | |
| Refund `invoice_id` uniqueness | **NOT DOCUMENTED** for refunds (field described only as "The API caller-provided external invoice ID for this order."). `[spec]` | payments_payment_v2.json |
| Order `invoice_id` uniqueness (account setting, default on) | "invoice_id values are required to be unique within each merchant account by default. Although the uniqueness validation is configurable, disabling this behavior will remove the account's ability to use invoice_id in other APIs as an identifier." `[page]` ; 422 `DUPLICATE_INVOICE_ID`: "Duplicate Invoice ID detected. To avoid a potential duplicate transaction your account setting requires that Invoice Id be unique for each transaction." `[page]` | https://developer.paypal.com/api/orders/v2/orders-create ; https://developer.paypal.com/api/rest/reference/orders/v2/errors/ |
| Create order twice without key | Inferred: two orders (no money moves until approval + capture). Not stated. | |
| Invoices: create twice | Inferred: two drafts; `invoice_number` "Default is the number that is auto-incremented number from the last number." Duplicate-number error **NOT DOCUMENTED** in spec (create 422 has no enumerated issues). `[spec]` | invoicing_v2.json |
| Invoices: send twice | "After you send an invoice, resending it has no effect." `[spec]` | invoicing_v2.json, POST `/v2/invoicing/invoices/{invoice_id}/send` |
| Subscriptions create twice without key | Inferred: two subscriptions (each needs payer approval). Not stated. | |

### C. Timeouts
- Create/authorize/capture can answer `202 Accepted`: "The request has been accepted for processing, but the processing has not been completed yet." `[spec]` checkout_orders_v2.json.
- Server processing time or recommended client timeout: **NOT DOCUMENTED**.

---

## 2. Square

### A. Idempotency (`idempotency_key` in the JSON body)

| Rule | Quote | URL |
|---|---|---|
| CreatePayment: required, 1-45 chars | "A unique string that identifies this `CreatePayment` request. Keys can be any valid string but must be unique for every `CreatePayment` request." `maxLength: 45` `[spec]` | https://raw.githubusercontent.com/square/connect-api-specification/master/api.json (`CreatePaymentRequest`) |
| RefundPayment: required | "...must be unique for every `RefundPayment` request. Keys are limited to a max of 45 characters..." `[spec]` | same (`RefundPaymentRequest`) |
| PayOrder: required, max 192 | "If you are unsure whether a particular payment request was completed successfully, you can reattempt it with the same idempotency key without worrying about duplicate payments." `[spec]` | same (`PayOrderRequest`) |
| CreatePaymentLink: optional, max 192; no key = independent | "If you do not provide a unique string (or provide an empty string as the value), the endpoint treats each request as independent." `[spec]` | same (`CreatePaymentLinkRequest`) |
| CreateInvoice / PublishInvoice: optional, max 128 | "If you do not provide `idempotency_key` (or provide an empty string as the value), the endpoint treats each request as independent." `[spec]` | same |
| CreateOrder: optional, max 192 | "...you can try it again with the same idempotency key without worrying about creating duplicate orders." `[spec]` | same |
| CompletePayment: no key at all | `CompletePaymentRequest` has only `version_token` `[spec]` | same |
| Same key, same request | "Instead of getting an error, the endpoint returns the response as the first successful `CreatePayment` response." `[page]` ; "if you retry the call using the same idempotency key and same request details, the response returns a `200` status code" `[page]` | https://developer.squareup.com/docs/build-basics/common-api-patterns/idempotency ; https://developer.squareup.com/docs/build-basics/general-considerations/using-rest-api |
| Same key, different request | "If you retry the call using the same idempotency key and change any of the request details, you get a `400 Bad Request` status code" `[page]` ; enum `IDEMPOTENCY_KEY_REUSED`: "The provided idempotency key has already been used." `[spec]` | using-rest-api page ; api.json `ErrorCode` |
| Concurrent same key | **NOT DOCUMENTED** | |
| Retention window | **NOT DOCUMENTED** (docs, blog and forum threads checked) | |
| Scope (per endpoint / per seller / per app) | **NOT DOCUMENTED**; descriptions say "unique for every `CreatePayment` request", which suggests per endpoint. | |
| Secondary (Square staff, forum) | "you can call `CreatePayment` again with the same `idempotency_key`. If the payment was successful on the first request then your application will get the payment response." | https://developer.squareup.com/forums/t/createpayment-node-js-sdk-api-call-times-out-but-still-creates-payment/8862 (secondary) |

### B. Natural guards

| Rule | Quote | URL |
|---|---|---|
| CompletePayment on an already COMPLETED payment | **NOT DOCUMENTED**. Related enum: `DELAYED_TRANSACTION_CAPTURED`: "The application tried to capture a delayed-capture payment that was already captured." `[spec]` (may belong to older APIs). Optional optimistic lock: `version_token` "If the server has a different version of the Payment, the update fails and a response with a VERSION_MISMATCH error is returned." `[spec]` | api.json |
| Delayed capture windows | 36 h card-present, 7 days card-not-present; default `delay_action` is `CANCEL`. `[page]` | https://developer.squareup.com/docs/payments-api/take-payments/card-payments/delayed-capture |
| Partial / multiple refunds | "You can create partial payment refunds against a single `Payment` object." "There is a limit of 20 refunds per payment ID." "You cannot refund more than what was originally collected." `[page]` | https://developer.squareup.com/docs/payments-api/refund-payments |
| Refund limit is checked synchronously | `amount_money`: "This amount cannot be more than the `total_money` value of the payment minus the total amount of all previously completed refunds for this payment." `[spec]` ; `REFUND_AMOUNT_INVALID`: "The requested refund amount exceeds the amount available to refund." `[spec]` | api.json |
| A pending refund blocks another | `REFUND_ALREADY_PENDING`: "The payment already has a pending refund." `[spec]` (when exactly this fires vs. "previously completed refunds": **NOT DOCUMENTED**) | api.json `ErrorCode` |
| Refund outcome can be async | "the response might show the status as `PENDING` because Square is still processing the refund." Statuses PENDING / COMPLETED / REJECTED / FAILED. `[page]` | refund-payments page |
| Only COMPLETED payments are refundable | "You can only refund payments with the status of `COMPLETED`. For a card payment, you cannot refund an `APPROVED` payment" `[page]` | same |
| PublishInvoice twice | `version`: "This must match the current version of the invoice; otherwise, the request is rejected." `[spec]` (second publish with the old version is rejected; inferred) | api.json |
| PayOrder side effect | "Any approved payments that reference the same `order_id` not specified in the `payment_ids` is canceled." `[spec]` | api.json (PayOrder) |
| `reference_id` on payments/orders | Informational: "A user-defined ID to associate with the payment." `[spec]` | api.json |
| `invoice_number` | "The value is unique within a location." `[spec]` (error on duplicate: **NOT DOCUMENTED**) | api.json (`Invoice`) |

### C. Timeouts
**NOT DOCUMENTED** (no server processing time or client timeout found).

---

## 3. Adyen Checkout API (v71/v72)

### A. Idempotency (`Idempotency-Key` header)

All quotes in this block are from https://docs.adyen.com/development-resources/api-idempotency (fetched as `.md`, full text) unless noted.

| Rule | Quote |
|---|---|
| Header, length | "send a request with the `idempotency-key:<key>` in the header. The `<key>` is a unique identifier for the message with a maximum of 64 characters." `[page]` |
| Endpoints | "The Adyen API supports idempotency on POST requests". Spec v72 declares the header on `/payments`, `/payments/{paymentPspReference}/refunds`, `/cancels`, `/payments/{paymentPspReference}/cancels`, `/captures`, `/reversals`, `/paymentLinks`, `/sessions`. `[spec]` https://raw.githubusercontent.com/Adyen/adyen-openapi/main/json/CheckoutService-v72.json |
| Same key, same body | "If the Adyen payments platform already processed the request, the response to the first attempt will be returned without duplication." "To verify that a request was processed idempotently, check the `idempotency-key` HTTP header returned in the response." `[page]` |
| Retention and scope | "Keys are stored at a company account level. The system checks that the idempotency keys are unique to the company account. Idempotency keys are valid for a period of 7 to 14 days after first submission." "If you are targeting multiple regional endpoints simultaneously, idempotency keys will not be checked for duplication in other regions." `[page]` |
| In flight | "If you submit a duplicate request before the first request has completed, the API returns an **HTTP 422 – Unprocessable Entity** or **HTTP 409 - Conflict** status with the error code **704: "request already processed or in progress"**." `[page]` |
| Transient errors | "The response will contain an HTTP header **transient-error** with the value **true**, which indicates that the request can be retried at a later time using the same idempotency key. If the API does not return a transient error header, or returns a header with a value of false, do not retry the request." `[page]` |
| Store down | "the API returns an **HTTP 503 – Service Unavailable** status with the error code **703: "required resource temporarily unavailable"**." `[page]` |
| Same key, different body | **NOT DOCUMENTED**. (704 text says "already processed or in progress"; whether a body mismatch returns 704, replays, or errors is not stated.) |

### B. Natural guards

| Rule | Quote | URL |
|---|---|---|
| Platform accounting rules | "Refunds: when multiple refunds are allowed, by default the total refunded value cannot exceed the captured amount." "Captures: when partial captures are allowed, it is not possible to capture a higher amount than the authorized one." `[page]` | api-idempotency page |
| Refund is accepted, outcome async | "You get the outcome of the request asynchronously, in a **REFUND** webhook ... You can also perform multiple partial refunds, as long as their sum doesn't exceed the captured amount." Response `status`: "This will always have the value **received**." (HTTP 201) `[spec]` | CheckoutService-v72.json |
| Over-refund fails in the webhook | REFUND webhook `success: false` reasons include "Requested refund amount too high", "Already partially refunded, new requested refund amount too high", "Already fully refunded, no balance available for new requested refund", "Transaction hasn't been captured, refund not possible" `[page]` | https://docs.adyen.com/online-payments/refund |
| Late failure after success | "Although rare, a refund can fail after you received a REFUND webhook with `success: true`." `[page]` | same |
| Capture on auto-captured payment | "making capture requests for payments that are captured automatically does not result in double charges." `[spec]` | CheckoutService-v72.json (`/captures`) |
| Cancel | "returns a unique reference for this request. You get the outcome of the request asynchronously, in a **CANCELLATION** webhook." status always `received`. Cancel twice: **NOT DOCUMENTED** (expected webhook failure). `[spec]` | same |
| `reference` (merchantReference) not enforced | "The reference to uniquely identify a payment. ... We strongly recommend that you use a unique value for each transaction." `[spec]` | same (`PaymentRequest.reference`) |
| Refund `reference` | "Your reference for the refund request. Maximum length: 80 characters." (no uniqueness) `[spec]` | same |
| paymentLinks / sessions twice | Inferred: a new link / session each call. Not stated. | |

### C. Timeouts

| Rule | Quote | URL |
|---|---|---|
| Idle connection timeout | "Adyen endpoints have a 60-second time-out for inactive HTTP connections with keepalive enabled." "We recommend you set the client-side HTTP keepalive timeout to be shorter than 60 seconds, for example between 30 and 50 seconds." `[page]` | https://docs.adyen.com/development-resources/live-endpoints |
| 408 | "You can retry the request." `[page]` | https://docs.adyen.com/development-resources/response-handling |
| Server processing time / read timeout | **NOT DOCUMENTED** | |

---

## 4. Razorpay

### A. Idempotency

| Rule | Quote | URL |
|---|---|---|
| Only header-based idempotency is RazorpayX payouts | header `X-Payout-Idempotency`; "Currently, idempotency is supported only on the Create Payout API and the Composite APIs." Key "4-36 characters"; "A different payload will be rejected as a `BAD_REQUEST`." "Idempotency key has been made mandatory for all payout requests since March 15, 2025." `[page]` | https://razorpay.com/docs/api/x/payout-idempotency/make-request/ |
| Refund `receipt` is the refund idempotency key (optional) | `receipt`: "A unique identifier provided by you for your internal reference." Error 400 "Duplicate receipt found for this refund request." Cause: "The value passed in the `receipt` parameter has already been used for an earlier refund on the same payment. `receipt` is treated as an idempotency key." `[page]` | https://razorpay.com/docs/api/refunds/create-normal/ |
| Order `receipt` (optional) | "Receipt number that corresponds to this order, set for your internal reference. Can have a maximum length of 40 characters and has to be unique." Error 400 "Duplicate request. This request has already been processed." Cause: "`receipt` is treated as an idempotency key, so a second create call with the same value is rejected." Solution: "...or fetch the existing order created with the same receipt and reuse it." `[page]` | https://razorpay.com/docs/api/orders/create/ |
| Behaviour on duplicate: reject, not replay | Both `receipt` cases return 400, not the original object. | as above |
| Retention / window for `receipt` checks | **NOT DOCUMENTED** | |
| Capture, payment links, settlements: header | **NOT DOCUMENTED** (none exists). | |

### B. Natural guards

| Rule | Quote | URL |
|---|---|---|
| Capture amount must equal authorized | "The amount to be captured (should be equal to the order amount, in the smallest unit of the currency)." Error "Capture amount must be equal to the amount authorized." `[page]` | https://razorpay.com/docs/api/payments/capture/ |
| Capture twice | 400 "Your payment has been declined as the order is already paid. Please initiate the payment with a new order." Cause: "This payment has already been captured." Also 400 "Payment is not in authorized state." `[page]` (which of the two a second capture gets: **NOT DOCUMENTED**, run both) | same |
| Concurrent capture/refund | 400 "Request failed because another payment operation is in progress." Cause: "A concurrent operation (another capture or a refund) is already running for this payment." `[page]` | same; also on create-normal refund page |
| Multiple partial refunds | "You can issue multiple, partial refunds as long as their sum does not exceed the captured amount." `[page]` | https://razorpay.com/docs/payments/refunds/issue/ |
| Over-refund: sync | 400 "The refund amount provided is greater than amount captured." ; 400 "The payment has been fully refunded already." `[page]` | https://razorpay.com/docs/api/refunds/create-normal/ |
| Refund `amount` optional? | Page states "Omitting `amount` is valid and triggers a full refund." `[page]` (the same fetch also called it mandatory: ambiguous; run both) | same |
| Refund async failure | statuses `pending` / `processed` / `failed`; "Normal refunds are not possible for a payment which is more than 6 months old. Instant refunds can sometimes fail because of customer's account or bank-related issues." `[page]` | https://razorpay.com/docs/payments/refunds/ |
| Payment link `reference_id` (optional) | "Reference number tagged to a Payment Link. Must be a unique number for each Payment Link. The maximum character limit supported is 40." Error 400 "payment link creation with reference ID already attempted" `[page]` (one of three fetches returned different wording; two agreed on this) | https://razorpay.com/docs/api/payments/payment-links/create-standard/ |
| Instant settlement duplicate | 400 "Duplicate ondemand settlement request." described as "An Instant Settlement request with the same characteristics (amount, idempotency key, or other request signature) was already submitted recently." Window for "recently": **NOT DOCUMENTED**. No idempotency header documented on the page. `[page]` | https://razorpay.com/docs/api/settlements/instant/create/ |
| Instant settlement concurrent | 400 "Another payout operation for merchant is in progress. Please try again later." `[page]` | same |
| Instant settlement balance guard | 400 "Amount requested for the ondemand settlement exceeds the settlement balance." `[page]` | same |
| Orders / links without a reference | Inferred: each call creates a new object (references are optional). | |

### C. Timeouts
**NOT DOCUMENTED** (no server time or client timeout found; the errors overview URL returned 404).

---

## 5. Paddle Billing

### A. Idempotency

| Rule | Quote | URL |
|---|---|---|
| No idempotency key | The official OpenAPI file contains **0** occurrences of "idempot"; POST `/transactions`, `/adjustments`, `/subscriptions/{id}/charge` declare no header parameters for it. `[spec]` | https://raw.githubusercontent.com/PaddleHQ/paddle-openapi/main/v1/openapi.yaml |
| API "About" sections | Authentication, Paddle IDs, Data types, Pagination, Filter/search/sort, Related entities, Errors, Rate limiting, Versioning: none covers idempotency. `[page]` | https://developer.paddle.com/api-reference/about/ |
| 5xx advice (dangerous without keys) | "This means there's a problem with the Paddle API rather than your request. Retry with exponential backoff, or check our status page if the issue persists." `[page]` | https://developer.paddle.com/api-reference/about/errors |
| Conclusion | Confirmed: Paddle Billing documents no idempotency key. | |

### B. Natural guards

| Rule | Quote | URL |
|---|---|---|
| Create transaction twice | 201 "The request has succeeded and a new resource has been created as a result." No dedup documented → inferred two transactions. `[spec]` | openapi.yaml |
| Refunds pending approval | "Most refunds for live accounts are created with the status of `pending_approval` until reviewed by Paddle, but some are automatically approved. For sandbox accounts, Paddle automatically approves refunds every ten minutes." `[spec]` | openapi.yaml (POST `/adjustments`) |
| Second adjustment while a refund is pending | 400 `adjustment_pending_refund_request`: "You are unable to create further adjustments against this transaction as there is a pending refund request" `[page]` | https://developer.paddle.com/errors/adjustments/adjustment_pending_refund_request/ |
| Item over remaining | 400 `adjustment_amount_above_remaining_allowed` ("the total amount left to adjust on the item") `[page]` | https://developer.paddle.com/errors/adjustments/adjustment_amount_above_remaining_allowed/ |
| Total over remaining | 400 `adjustment_total_amount_above_remaining_allowed`: "The adjustment amount exceeds the total amount left to adjust." `[page]` | https://developer.paddle.com/errors/adjustments/adjustment_total_amount_above_remaining_allowed/ |
| Item already fully adjusted | 400 `adjustment_transaction_item_has_already_been_fully_adjusted`: "You are attempting to adjust a line item that has already been fully adjusted" `[page]` | https://developer.paddle.com/errors/adjustments/adjustment_transaction_item_has_already_been_fully_adjusted/ |
| Net effect for a duplicated refund | Live: second call 400 while the first is `pending_approval`; after approval (or sandbox auto-approval every 10 min, or auto-approved refunds) a second partial refund succeeds until the remaining amount is used. Inferred from the rows above. | |
| One-time charge twice | No dedup documented → inferred two charges. Rate guards: 429 `subscription_immediate_charge_hour_limit_exceeded` (example detail "Limit: 20 per hour"), 429 `subscription_immediate_charge_24_hour_limit_exceeded` (example "Limit: 20 per 24 hours"); template text uses `%d`, so the number may vary. `[page]` | https://developer.paddle.com/errors/subscriptions/subscription_immediate_charge_hour_limit_exceeded/ ; .../subscription_immediate_charge_24_hour_limit_exceeded/ |
| Lock before renewal | 409 `subscription_locked_processing`: "unable to update subscription 30m0s before processing" `[page]` | https://developer.paddle.com/errors/subscriptions/subscription_locked_processing/ |
| Merchant reference | none (no unique merchant reference field on these endpoints). | |

### C. Timeouts
- One-time charge: "When an update results in an immediate charge, responses may take longer than usual while a payment attempt is processed." `[spec]` openapi.yaml.
- Numeric server/client timeout: **NOT DOCUMENTED**.

---

## 6. Coinbase CDP API v2 — POST `/v2/evm/accounts/{address}/send/transaction`

### A. Idempotency (`X-Idempotency-Key`)

| Rule | Quote | URL |
|---|---|---|
| Header (spec) | "An optional string request header for making requests safely retryable. When included, duplicate requests with the same key will return identical responses." `maxLength: 128, minLength: 1` `[spec]` | https://raw.githubusercontent.com/coinbase/cdp-sdk/main/openapi.yaml |
| Format (docs, stricter than spec) | "The idempotency key **must** be a valid UUID v4 string. Any other format will be rejected by the API." `[page]` | https://docs.cdp.coinbase.com/api-reference/v2/idempotency |
| Window | "Processes the request as normal if it's the first use of the key within the last 24 hours" ; "Key lifetime: Keys should be unique within a rolling 24-hour timeframe." `[page]` | same |
| Same key, same payload | "Returns the exact same response as the first request if the same request is retried with the same key" ; "Duplicate requests with the same key count towards your API rate limits" `[page]` | same |
| Same key, different payload | 422 `idempotency_error`: "Idempotency key '8e03978e-40d5-43e8-bc93-6894a57f9324' was already used with a different request payload. Please try again with a new idempotency key." `[spec]` | openapi.yaml |
| Concurrent | 409 `already_exists`: "Another request with the same idempotency key is currently processing." `[spec]` ; docs: "This error occurs in certain highly-concurrent scenarios whereby you send multiple requests within a short period with the same idempotency key." `[page]` | openapi.yaml ; idempotency page |
| Endpoints | "Generally, all `POST` endpoints that modify state (like creating accounts or signing transactions) support idempotency." `[page]` | idempotency page |
| Are error responses cached? | **NOT DOCUMENTED** | |

### B. Natural guards

| Rule | Quote | URL |
|---|---|---|
| 500 = unknown outcome | "your operation's status should be treated as unknown by your application, as it could have been a success within the CDP back-end." `[spec]` (`internal_server_error` instructions) | openapi.yaml |

### C. Timeouts
- Error types `timed_out` ("a request exceeds the maximum allowed processing time") and `client_closed_request` exist; the example retry code uses `timeout = 30000` ms. `[spec]` No documented server processing limit: **NOT DOCUMENTED**.

---

## Biggest gaps (run both variants)

1. Same key + different body: NOT DOCUMENTED for PayPal and Adyen (Square: 400 `IDEMPOTENCY_KEY_REUSED`; CDP: 422).
2. Square: key retention, concurrency, and CompletePayment on an already-completed payment.
3. Razorpay: which error a second capture gets; window for `receipt` duplicate checks and for "recently" on settlements.
4. PayPal: full refund (empty body) on an already fully refunded capture; duplicate invoice numbers in Invoicing v2.
