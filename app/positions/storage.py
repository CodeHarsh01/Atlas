from app.database.mongo import positions


def load_positions():
    return list(
        positions.find(
            {},
            {
                "_id": 0
            }
        )
    )


def save_positions(all_positions):

    positions.delete_many({})

    if all_positions:
        positions.insert_many(all_positions)


def save_position(position):
    """
    Save a single paper BTST position.

    Existing positions are preserved.
    """

    positions.insert_one(position)


def delete_position(symbol):
    """
    Remove a position by symbol.
    """

    positions.delete_one({
        "symbol": symbol
    })


def update_position(symbol, updates):
    """
    Update an existing position.
    """

    positions.update_one(
        {
            "symbol": symbol
        },
        {
            "$set": updates
        }
    )