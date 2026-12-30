# Lords of War diplomacy

## Playing the overhaul

Open an owned town and select **Trade**.

* **Policies** controls foreign trade and transit separately. House restrictions override town exceptions.
* **Requests** lets you seek supplies from one house, several houses, a region, or the kingdom. Select a recurring delivery for 10–52 weeks. Quantities are per shipment. The three highest-ranked offers can be negotiated separately. A partial agreement reduces the quantity still available to negotiate.
* **Negotiations** lists pending bids and replies. Allow a week for the council to consider each bid. Check the receiving town and payment before submitting a counteroffer. Cargo travels on the map.

Under **Diplomacy → Houses**, expand a house.

* **Economy** contains concessions, import and export restrictions, embargoes, commercial transit, relief, weekly subsidies and requests directed at a third house. Removing a restriction does not refund lost opinion.
* **Military** contains access, territorial marriage proposals, intervention, assistance and war declarations. A marriage can be political, defensive, offensive or mutual. A binding call still requires an answer. Breaking the military pact leaves the marriage intact.
* Open a war reason to preview reactions, settlement claims and approval. Review binding orders, compensation proposals and other outstanding requests above the house list.

Non-militia armies may cross neutral borders. Unauthorized movement grants retaliation. Combined foreign strength determines the weekly penalty. A war declaration is required before combat.

Four uninterrupted weeks of garrisoned occupation unlock **Conquer** in the settlement's occupation panel. You can conquer beyond your war aims for a base penalty of 20 opinion with each house shown. **Transfer occupation** hands control and progress to another house on the same side of this war. Stationed troops remain under their own banners. A siege pauses progress. Removing the garrison or ending the war without securing the settlement returns control to its original house. Peace can transfer land earlier or without occupation.

Open **Wars** for your own fronts. Leaders negotiate the shared treaty. Supporting houses may seek their own peace and ask their leader for permission to withdraw. Town value, military strength, war score and exhaustion inform the AI's response. There is no enforced truce.

## Balancing and verification

* `game/accords.py` contains the reaction table, authorization factor, overreach cost, trespass ceiling and grievance durations. Dates are stored in days and council intervals use the calendar's week constant.
* `game/envoys.py` handles private proposals, independent access and marriages, feudal obligations, compensation, assistance and AI initiatives. The aid penalty and allegiance effects are provisional.
* `game/customs.py` handles commercial access, route selection and diminishing aid returns. A blocked shipment can wait until a route reopens.
* `game/requests.py` ranks supplier bids and manages outstanding quantities. `game/deals.py` rechecks supply and actual freight when signing.
* `game/warfare.py` values settlement concessions and generates AI peace compromises. `game/siege.py` handles occupation progress.

The tests in `tests/test_diplomatic_rules.py` run in disposable campaigns. Run the complete integration suite from the project directory with `.\.venv\Scripts\python.exe -m unittest discover -s tests`.
