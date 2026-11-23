import unittest

def calculate_yoy_profit_growth(prior_year_pat, current_year_pat):
    """
    Calculates the Year-over-Year (YoY) profit growth percentage.
    Formula: ((Current Year PAT - Prior Year PAT) / Prior Year PAT) * 100
    """
    if prior_year_pat == 0:
        return 0.0
    return ((current_year_pat - prior_year_pat) / prior_year_pat) * 100

class TestFinancialCalculations(unittest.TestCase):

    def test_yoy_profit_growth(self):
        # Historical profit data provided in the requirements
        prior_year_pat = 5304790
        current_year_pat = 10758700
        
        # Expected calculation: ((10758700 - 5304790) / 5304790) * 100
        # = (5453910 / 5304790) * 100 ≈ 102.8101
        expected_growth = ((current_year_pat - prior_year_pat) / prior_year_pat) * 100
        
        calculated_growth = calculate_yoy_profit_growth(prior_year_pat, current_year_pat)
        
        # Verify the calculation is correct
        self.assertAlmostEqual(calculated_growth, expected_growth, places=4)
        
        # Print for visual confirmation
        print(f"Prior Year PAT: {prior_year_pat}")
        print(f"Current Year PAT: {current_year_pat}")
        print(f"Growth %: {calculated_growth:.4f}%")

if __name__ == '__main__':
    unittest.main()
