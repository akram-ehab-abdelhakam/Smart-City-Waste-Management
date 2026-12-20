"""
agents.py
=========
The three agent types of the smart-city waste-management system:

* ``SmartBinAgent``  - proactive agent: watches its own fill level and calls for
                       a truck when it reaches its threshold.
* ``TruckAgent``     - utility-based agent: compares the open calls, bids for the
                       one with the highest utility and drives there if it wins.
* ``LandfillAgent``  - reactive coordinator: owns the FIFO queue that decides
                       which truck may dump its waste.

Bins and trucks negotiate with the Contract Net Protocol. The messages are
plain method calls named after the FIPA performatives:

    bin   -> truck   receive_cfp              call for proposals
    truck -> bin     receive_proposal         the bid (a cost, lowest wins)
    bin   -> truck   receive_accept_proposal  the job is yours
    bin   -> truck   receive_reject_proposal  another truck was cheaper
    truck -> bin     receive_inform_done      the bin has been emptied
"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Optional

import mesa

if TYPE_CHECKING:  # imported only for type hints (avoids circular imports)
    from model import WasteManagementModel


FULL_LEVEL = 0.8    # a bin counts as "full" in every statistic from this level
# Cells of driving a truck accepts for every step a bin has already waited.
# Chosen with experiments.py on separate seeds (results/vary_wait_weight.csv).
WAIT_WEIGHT = 0.5


def manhattan_distance(pos_a: tuple[int, int], pos_b: tuple[int, int]) -> int:
    """Grid distance between two cells (|dx| + |dy|).

    Manhattan distance is enough for this simulation: trucks move one cell
    per tick along the axes, so this is the real number of ticks needed.
    """
    return abs(pos_a[0] - pos_b[0]) + abs(pos_a[1] - pos_b[1])


class SmartBinAgent(mesa.Agent):
    """A static bin that monitors its own waste level.

    Parameters
    ----------
    unique_id : int
        Mesa identifier for this agent.
    model : WasteManagementModel
        The simulation the bin belongs to.
    capacity : int
        Maximum amount of waste the bin can hold.
    threshold : float
        Fraction of ``capacity`` that triggers a Call for Proposal (0.8 = 80%).
    generation_rate : int
        Waste units added to the bin on every tick (citizens throwing rubbish).
    initial_fill : tuple[float, float]
        Range (fraction of capacity) of the random starting fill level.
    """

    def __init__(
        self,
        unique_id: int,
        model: "WasteManagementModel",
        capacity: int = 100,
        threshold: float = 0.8,
        generation_rate: int = 2,
        initial_fill: tuple[float, float] = (0.35, 0.75),
    ) -> None:
        super().__init__(unique_id, model)

        # --- Physical properties -----------------------------------------
        self.capacity = capacity
        # Bins start part-way full so the first Contract Net auctions happen
        # within a few ticks instead of after a long, quiet warm-up.
        low, high = initial_fill
        self.waste_level = self.model.random.randint(int(capacity * low), int(capacity * high))
        self.generation_rate = generation_rate

        self.overflow = 0             # waste that did not fit (lost on the street)

        # --- Contract Net Protocol state ---------------------------------
        self.threshold = threshold
        self.assigned_truck: Optional["TruckAgent"] = None
        self.waiting_since: Optional[int] = None   # tick of the first open call
        self.proposals: dict["TruckAgent", dict] = {}  # bids of this round

    @property
    def fill_ratio(self) -> float:
        """Current fill level as a fraction of the bin capacity (0.0 - 1.0)."""
        return self.waste_level / self.capacity

    @property
    def is_full(self) -> bool:
        """True from 80% on. Used by the statistics, whatever the threshold is."""
        return self.fill_ratio >= FULL_LEVEL

    @property
    def needs_truck(self) -> bool:
        """True when the bin passed its threshold and no truck is coming yet."""
        return self.assigned_truck is None and self.fill_ratio >= self.threshold

    @property
    def waiting_time(self) -> int:
        """Steps since the first call for proposals that is still unanswered."""
        if self.waiting_since is None:
            return 0
        return self.model.current_tick - self.waiting_since

    def step(self) -> None:
        """Collect the waste of the citizens. What does not fit is overflow."""
        level = self.waste_level + self.generation_rate
        lost = max(0, level - self.capacity)
        self.waste_level = level - lost
        self.overflow += lost
        self.model.waste_overflow += lost

    # ------------------------------------------------------------------
    # Contract Net Protocol - manager side
    # ------------------------------------------------------------------
    def call_for_proposals(self) -> None:
        """Proactive behaviour: ask every truck for a bid when a truck is needed."""
        self.proposals = {}
        if not self.needs_truck:
            return
        if self.waiting_since is None:
            self.waiting_since = self.model.current_tick
        for truck in self.model.trucks:
            truck.receive_cfp(self)

    def receive_proposal(self, truck: "TruckAgent", bid: dict) -> None:
        """Store the bid of one truck: {"cost", "dist", "pen"}."""
        self.proposals[truck] = bid

    def award(self) -> Optional["TruckAgent"]:
        """Give the job to the lowest bid and reject the others.

        Returns the winning truck, or ``None`` when nobody sent a bid.
        """
        if not self.proposals:
            return None

        winner = min(self.proposals, key=lambda t: self.proposals[t]["cost"])
        cost = self.proposals[winner]["cost"]
        losers = [t for t in self.proposals if t is not winner]
        auction = self._auction_record(winner)

        self.assigned_truck = winner
        self.waiting_since = None
        winner.receive_accept_proposal(self)
        for truck in losers:
            truck.receive_reject_proposal(self)

        self.model.contracts_awarded += 1
        self.model.last_auction = auction
        self.model.events.append({"type": "cfp", "retry": 0, **auction})

        n_trucks = len(self.model.trucks)
        n_bids = len(self.proposals)
        self.model.log(
            f"Bin {self.unique_id} full ({self.waste_level}/{self.capacity}) "
            f"sent CFP to {n_trucks} trucks", tag="CFP", plain=False)
        self.model.log(
            f"{n_bids} bid{'s' if n_bids != 1 else ''}, "
            f"{n_trucks - n_bids} declined", tag="BID", plain=False)
        self.model.log(
            f"Bin {self.unique_id} is full ({self.waste_level}/{self.capacity}) "
            f"-> Truck {winner.unique_id} won the bid (cost {cost:.1f})",
            tag="AWARD")
        if losers:
            names = ", ".join(str(t.unique_id) for t in losers)
            self.model.log(
                f"Bin {self.unique_id} rejected Truck {names}",
                tag="REJECT", plain=False)
        return winner

    def report_no_bid(self) -> None:
        """Nobody could help in this tick: the call stays open for the next one."""
        self.model.events.append(
            {"type": "cfp", "retry": self.waiting_time + 1, **self._auction_record(None)})
        if self.waiting_time == 0:
            self.model.log(
                f"Bin {self.unique_id} full ({self.waste_level}/{self.capacity}) "
                f"but no truck can bid", tag="WARN")

    def receive_inform_done(self, amount: int) -> None:
        """The truck took ``amount`` units: the contract is finished."""
        self.waste_level -= amount
        self.assigned_truck = None

    def _auction_record(self, winner: Optional["TruckAgent"]) -> dict:
        """Plain description of this auction for the web front-ends."""
        return {
            "tick": self.model.current_tick, "bin": self.unique_id,
            "level": self.waste_level, "waited": self.waiting_time,
            "bids": [{"truck": t.unique_id, **bid} for t, bid in self.proposals.items()],
            "declined": [{"truck": t.unique_id, "reason": t.why_no_bid(self)}
                         for t in self.model.trucks if t not in self.proposals],
            "winner": winner.unique_id if winner else None,
        }


class TruckAgent(mesa.Agent):
    """A collection truck that moves on the grid and carries waste.

    Parameters
    ----------
    unique_id : int
        Mesa identifier for this agent.
    model : WasteManagementModel
        The simulation the truck belongs to.
    capacity : int
        Maximum load the truck can carry before it must visit the landfill.
    """

    # Possible truck states (plain strings keep the state machine obvious).
    IDLE = "idle"                 # free: answers calls for proposals
    TO_BIN = "to_bin"             # driving to the bin it won
    TO_LANDFILL = "to_landfill"   # full, driving to the landfill
    QUEUED = "queued"             # waiting in the landfill FIFO queue

    def __init__(
        self,
        unique_id: int,
        model: "WasteManagementModel",
        capacity: int = 100,
    ) -> None:
        super().__init__(unique_id, model)

        # --- Physical properties -----------------------------------------
        self.capacity = capacity
        self.load = 0                 # waste currently carried

        # --- Task / state-machine properties ------------------------------
        self.state = self.IDLE
        self.target_bin: Optional["SmartBinAgent"] = None
        self.last_bid = 0.0           # most recent bid sent (shown in the UI)
        self.open_calls: list["SmartBinAgent"] = []      # CFPs of this round
        self.chosen_bin: Optional["SmartBinAgent"] = None  # call it bid for
        self.route: list[tuple[int, int]] = []   # cached road path (cells ahead)
        self.route_goal: Optional[tuple[int, int]] = None

    # ------------------------------------------------------------------
    # Convenience properties used by the bidding and movement logic
    # ------------------------------------------------------------------
    @property
    def free_capacity(self) -> int:
        """How much more waste the truck can still pick up."""
        return self.capacity - self.load

    @property
    def is_full(self) -> bool:
        """True when the truck can no longer collect any waste."""
        return self.free_capacity <= 0

    @property
    def is_busy(self) -> bool:
        """True when the truck is already committed to a job/queue."""
        return self.state != self.IDLE

    @property
    def needs_dump(self) -> bool:
        """True when the truck should go to the landfill.

        A truck is considered "full" in practice when it is physically full
        **or** when it no longer has enough room to empty even one full bin.
        This prevents a truck from idling forever at, for example, 95/100.
        """
        return self.is_full or self.free_capacity < self.model.min_bin_waste

    def has_room_for(self, bin_agent: "SmartBinAgent") -> bool:
        """A truck must be able to empty the whole bin in one go."""
        return self.free_capacity >= bin_agent.waste_level

    # ------------------------------------------------------------------
    # Contract Net Protocol - contractor side
    # ------------------------------------------------------------------
    def receive_cfp(self, bin_agent: "SmartBinAgent") -> None:
        """A bin asks for proposals: remember the call until it is answered."""
        self.open_calls.append(bin_agent)

    def bid_for(self, bin_agent: "SmartBinAgent") -> dict:
        """Cost of serving ``bin_agent``: distance + load penalty.

        Both terms are in cells, so neither one dominates the other:

        * farther bins cost more (longer trip),
        * fuller trucks cost more (the used capacity 0..100% is mapped to
          0..max_dimension cells).
        """
        distance = manhattan_distance(self.pos, bin_agent.pos)
        max_dimension = max(self.model.width, self.model.height)
        penalty = (self.load / self.capacity) * max_dimension
        return {"cost": round(distance + penalty, 2), "dist": distance,
                "pen": round(penalty, 1)}

    def utility(self, bin_agent: "SmartBinAgent") -> float:
        """How much this truck wants the job: weighted waiting time - cost."""
        return (self.model.wait_weight * bin_agent.waiting_time
                - self.bid_for(bin_agent)["cost"])

    def answer_calls(self) -> None:
        """Compare the open calls and bid only for the one with the best utility."""
        calls, self.open_calls = self.open_calls, []
        self.chosen_bin = None
        if self.is_busy or not calls:
            return                      # a busy truck never takes a second job

        possible = [b for b in calls if self.has_room_for(b)]
        if not possible:
            if self.load:               # bins are waiting but none fits: go empty
                self._head_to_landfill()
            return

        self.chosen_bin = max(possible, key=self.utility)
        bid = self.bid_for(self.chosen_bin)
        self.last_bid = bid["cost"]
        self.chosen_bin.receive_proposal(self, bid)

    def why_no_bid(self, bin_agent: "SmartBinAgent") -> str:
        """Reason shown in the auction panel for a truck that sent no bid."""
        if self.chosen_bin is not None and self.chosen_bin is not bin_agent:
            return f"bid for B{self.chosen_bin.unique_id}"
        return "busy" if self.is_busy else "no room"

    def receive_accept_proposal(self, bin_agent: "SmartBinAgent") -> None:
        """The bid won: remember the target and start driving."""
        self.target_bin = bin_agent
        self.state = self.TO_BIN
        self._plan_route(bin_agent.pos)

    def receive_reject_proposal(self, bin_agent: "SmartBinAgent") -> None:
        """The bid lost: the truck is free again for the other open calls."""
        self.chosen_bin = None

    def step(self) -> None:
        """Truck behaviour, chosen by the current state."""
        if self.state == self.TO_BIN:
            self._service_bin()
        elif self.state == self.TO_LANDFILL:
            self._drive_to_landfill()
        elif self.state == self.QUEUED:
            # Waiting in the landfill FIFO queue. The landfill releases us.
            pass

    # ------------------------------------------------------------------
    # Movement helpers
    # ------------------------------------------------------------------
    def _move_towards(self, target_pos: tuple[int, int]) -> None:
        """Move one cell along a shortest *road* path towards ``target_pos``.

        The path is planned once, when the truck gets its destination, and it
        is re-planned only when the destination changes.
        """
        if self.route_goal != target_pos:
            self._plan_route(target_pos)
        if self.route:
            next_pos = self.route.pop(0)
            # MultiGrid.move_agent removes the truck from its old cell and
            # places it on the new one; the bin can share the cell.
            self.model.grid.move_agent(self, next_pos)

    def _plan_route(self, target_pos: tuple[int, int]) -> None:
        """Breadth-first search over road cells: trucks never cross a block."""
        self.route = self.model.find_road_path(self.pos, target_pos)
        self.route_goal = target_pos

    def _head_to_landfill(self) -> None:
        self.state = self.TO_LANDFILL
        self._plan_route(self.model.landfill.pos)

    def _clear_route(self) -> None:
        self.route = []
        self.route_goal = None

    def _service_bin(self) -> None:
        """Drive to the assigned bin and empty it on arrival."""
        bin_agent = self.target_bin
        # Not there yet -> take one step.
        if self.pos != bin_agent.pos:
            self._move_towards(bin_agent.pos)
            return

        # --- Arrived: collect as much as fits -------------------------
        collected = min(self.free_capacity, bin_agent.waste_level)
        self.load += collected
        self.model.waste_collected += collected

        # Report back: the bin is free to call for another truck later.
        bin_agent.receive_inform_done(collected)
        self.target_bin = None
        self._clear_route()

        self.model.log(
            f"Truck {self.unique_id} collecting at Bin {bin_agent.unique_id}: "
            f"+{collected} waste ({self.load}/{self.capacity})", tag="LOAD"
        )
        self.model.events.append({"type": "collect", "truck": self.unique_id,
                                  "bin": bin_agent.unique_id, "amount": collected})

        if self.needs_dump:
            self._head_to_landfill()
            self.model.log(
                f"Truck {self.unique_id} is FULL ({self.load}/{self.capacity}) "
                f"-> heading to the landfill", tag="FULL"
            )
        else:
            self.state = self.IDLE

    # ------------------------------------------------------------------
    # Landfill coordination (shared resource)
    # ------------------------------------------------------------------
    def _drive_to_landfill(self) -> None:
        """Drive to the landfill, then join its FIFO queue."""
        landfill = self.model.landfill
        if landfill is None:
            self.state = self.IDLE
            return

        # Still on the road -> move one cell closer.
        if self.pos != landfill.pos:
            self._move_towards(landfill.pos)
            return

        # Arrived: request permission to dump (the "social law").
        landfill.enqueue(self)
        self.state = self.QUEUED
        self._clear_route()
        self.model.log(
            f"Truck {self.unique_id} requests to dump at Landfill "
            f"{landfill.unique_id} (queue position {landfill.queue_length})",
            tag="QUEUE"
        )
        self.model.events.append({"type": "queue", "truck": self.unique_id})


class LandfillAgent(mesa.Agent):
    """The city dump. Coordinates full trucks through a FIFO queue.

    This agent is a *reactive coordinator*: it does not look for work, it only
    reacts to trucks that request permission to dump.
    """

    def __init__(self, unique_id: int, model: "WasteManagementModel") -> None:
        super().__init__(unique_id, model)

        # --- Shared-resource coordination --------------------------------
        # ``deque`` gives O(1) append (arrival) and popleft (FIFO service).
        self.queue: deque["TruckAgent"] = deque()
        self.state = "idle"           # "idle" or "serving"
        self.processed_trucks = 0     # statistics for the console log
        self.total_waste_received = 0

    def enqueue(self, truck: "TruckAgent") -> None:
        """Register a full truck at the back of the FIFO queue.

        Called by the truck when it reaches the landfill.
        """
        if truck not in self.queue:
            self.queue.append(truck)

    @property
    def queue_length(self) -> int:
        """Number of trucks currently waiting to dump."""
        return len(self.queue)

    def step(self) -> None:
        """Serve exactly one queued truck per tick (FIFO social law).

        Serving a single truck per tick guarantees that two trucks never
        unload at the same time, which is the collision-avoidance rule of
        this shared resource.
        """
        if not self.queue:
            self.state = "idle"
            return

        self.state = "serving"
        truck: "TruckAgent" = self.queue.popleft()

        # Unload everything the truck is carrying and free its capacity.
        dumped = truck.load
        truck.load = 0
        truck.last_bid = 0.0
        truck.state = TruckAgent.IDLE

        # Update statistics.
        self.processed_trucks += 1
        self.total_waste_received += dumped
        self.model.waste_dumped += dumped

        # Divert a share of the load to the nearest recycling plant.
        recycled = int(dumped * self.model.recycle_rate)
        centers = self.model.recycling_centers
        plant = None
        if recycled and centers:
            plant = min(
                centers,
                key=lambda c: (manhattan_distance(c.pos, self.pos), c.processed),
            )
            plant.processed += recycled
            self.model.waste_recycled += recycled

        self.model.log(
            f"Landfill {self.unique_id} served Truck {truck.unique_id}: "
            f"dumped {dumped} waste (queue left: {self.queue_length})",
            tag="DUMP"
        )
        if plant is not None:
            self.model.log(
                f"{recycled} units diverted to Recycling Plant {plant.uid}",
                tag="RECYC")
        self.model.events.append({
            "type": "dump", "truck": truck.unique_id, "amount": dumped,
            "recycled": recycled if plant is not None else 0,
            "plant": plant.uid if plant is not None else None})
