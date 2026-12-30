package purchasing

import rego.v1

default allow := false
limit := 25000

allow if {
    input.goods + input.delivery <= limit
}
