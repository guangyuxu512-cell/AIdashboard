# Independent Douyin signing service

This service calculates the existing Python a_bogus signature only. Product
precheck, Compass selection and merchant-product reads call it from the RPA
execution core. Platform requests and store sessions stay on the executing
device. The product library and Operations do not receive a shop Cookie.

`POST /v1/sign` accepts the exact ASCII query, user agent, base64 request body,
`aid` and `page_id`; it returns only `signature`. The existing device bearer
credential and device ID are verified against the central device identity API;
this is an authentication dependency, not a signing or task-delivery hop. The
service caches successful identity checks for 30 seconds. An identity outage
after that interval makes signing temporarily unavailable; it must never be
reported as an expired shop session. Inputs are not logged or stored.

The exact platform request body is limited to 1 MiB. Its base64 encoding and
the enclosing JSON pass through a 1536 KiB limit at both the service and the
production signing location. SM3 uses the Python runtime's OpenSSL support;
startup fails if SM3 is unavailable, allowing the deployment to roll back.

The production container binds loopback port 18888. The existing
`center.mysiyuai.top/signing/` HTTPS route is a reverse proxy to this service;
the domain does not route the signing request through the center application.
No new DNS name is required. Network access, TLS and the gateway remain shared
availability dependencies; increasing the number of RPA devices does not by
itself prove the capacity of the server.

Roll out in this order: deploy and verify this service; deploy the backward
compatible product/Operations queue changes; publish compatible capability
packages; update idle RPA execution cores; verify real prechecks including SKU,
selection and store-product reads; finally retire the old product/center
signing endpoints and local algorithms only after all active devices and leased
tasks have switched. Until that final gate the old implementations are retained
solely as rollback/old-version compatibility. Failed or offline devices must be
reported instead of being assumed upgraded.
