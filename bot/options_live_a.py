"""Strategy A: options_live.py unchanged, plus the sideways rule, starting each day with the compounded balance."""
import compound
import options_live as bot
import sideways

compound.install("A")

if __name__ == "__main__":
    sideways.install()
    bot.main()
