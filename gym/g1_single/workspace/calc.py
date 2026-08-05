def running_total(nums):
    """Return a list where element i is the sum of nums[0] through nums[i].

    running_total([1, 2, 3]) -> [1, 3, 6]
    """
    out = []
    total = 0
    for n in nums:
        out.append(total)
        total += n
    return out
