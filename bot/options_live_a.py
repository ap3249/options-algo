"""Strategy A: options_live.py unchanged, starting each day with the compounded balance."""
import compound
import options_live as bot

compound.install("A")

if __name__ == "__main__":
    bot.main()
