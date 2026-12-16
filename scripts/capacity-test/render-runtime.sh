#!/usr/bin/env bash

set -euo pipefail

# Locate the Job template relative to this script.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE="$SCRIPT_DIR/runtime.yaml"

# Configure the selected runtime test scenario.
case "${1:-}" in
    light)
        JOB_NAME="capacity-runtime-light"
        CPU="200m"
        MEMORY_MIB="512"
        MEMORY_REQUEST="576Mi"
        MEMORY_LIMIT="640Mi"
        DURATION_SECONDS="300"
        JOB_DEADLINE="600"
        ;;

    baseline)
        JOB_NAME="capacity-runtime-baseline"
        CPU="400m"
        MEMORY_MIB="1024"
        MEMORY_REQUEST="1088Mi"
        MEMORY_LIMIT="1152Mi"
        DURATION_SECONDS="300"
        JOB_DEADLINE="600"
        ;;

    burst)
        JOB_NAME="capacity-runtime-burst"
        CPU="1000m"
        MEMORY_MIB="1536"
        MEMORY_REQUEST="1600Mi"
        MEMORY_LIMIT="1664Mi"
        DURATION_SECONDS="600"
        JOB_DEADLINE="900"
        ;;

    *)
        echo "Usage: $0 {light|baseline|burst}" >&2
        exit 1
        ;;
esac

# Verify that the required yq implementation is available.
if ! command -v yq >/dev/null 2>&1; then
    echo "Error: Mike Farah's yq v4 is required but is not installed." >&2
    exit 1
fi

if [[ "$(yq --version)" != *"github.com/mikefarah/yq/"*"version v4."* ]]; then
    echo "Error: Mike Farah's yq v4 is required." >&2
    exit 1
fi

# Expose the scenario configuration to yq.
export JOB_NAME
export CPU
export MEMORY_MIB
export MEMORY_REQUEST
export MEMORY_LIMIT
export DURATION_SECONDS
export JOB_DEADLINE

# Render the selected scenario without modifying the original template.
yq eval '
    .metadata.name = strenv(JOB_NAME) |
    .spec.activeDeadlineSeconds = env(JOB_DEADLINE) |

    .spec.template.metadata.labels.app = strenv(JOB_NAME) |

    .spec.template.spec.affinity.podAntiAffinity.requiredDuringSchedulingIgnoredDuringExecution[0] |= (
        .labelSelector.matchLabels.app = strenv(JOB_NAME)
) |

    .spec.template.spec.containers[0] |= (
        .resources.requests.cpu = strenv(CPU) |
        .resources.limits.cpu = strenv(CPU) |
        .resources.requests.memory = strenv(MEMORY_REQUEST) |
        .resources.limits.memory = strenv(MEMORY_LIMIT) |

        (.env[] | select(.name == "MEMORY_MIB").value) =
            strenv(MEMORY_MIB) |

        (.env[] | select(.name == "DURATION_SECONDS").value) =
            strenv(DURATION_SECONDS)
    )
' "$TEMPLATE"
