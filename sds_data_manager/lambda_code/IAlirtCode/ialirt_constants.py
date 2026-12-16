"""Constants shared by the I-ALiRT Lambdas."""

# A MAG or SWAPI day takes too long for one Lambda, so it is processed in
# this many equal parts, one Lambda run each.
DAY_PARTS = {"mag": 2, "swapi": 4}
