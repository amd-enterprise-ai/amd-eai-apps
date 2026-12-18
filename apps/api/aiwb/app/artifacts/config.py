# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Configuration for artifact export."""

import os

# Most stored bytes one export carries. An export deflates on the API pod's CPU while it holds one of
# the pod's export slots, and the route is cut off after 30 minutes, so a prefix too big to finish in
# that time would end as a truncated download. The default is about ten times a typical adapter, which
# runs near 1 GB, and still finishes inside the timeout at about 6 MiB/s. /download is not bound by
# it, since its bytes go from storage to the caller without passing through the API. Megabytes here
# are 1024 * 1024 bytes, as for MAX_FILE_SIZE_MB.
MAX_EXPORT_SIZE_MB = int(os.getenv("MAX_EXPORT_SIZE_MB", "10240"))
MAX_EXPORT_BYTES = MAX_EXPORT_SIZE_MB * 1024 * 1024
