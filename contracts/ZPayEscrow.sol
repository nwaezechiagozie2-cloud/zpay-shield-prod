// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function transfer(address, uint256) external returns (bool);
    function transferFrom(address, address, uint256) external returns (bool);
}

/// @notice Fixed-token, non-upgradeable escrow. No administrator can withdraw funds.
/// @dev RELEASED allocates the seller's claim. The seller separately signs a fresh
/// swap deposit transfer so expired quotes cannot trap or misroute the claim.
contract ZPayEscrow {
    enum State { CREATED, FUNDED, DELIVERED, RELEASED, REFUNDED, DISPUTED }
    struct Order {
        address merchant;
        address buyer;
        address arbiter;
        uint256 amount;
        uint256 deliveryWindow;
        uint256 inspectionWindow;
        uint256 deliveryDeadline;
        uint256 inspectionDeadline;
        bytes32 payoutHash;
        bytes32 deliveryHash;
        State state;
        uint256 merchantClaim;
        uint256 buyerRefund;
        address settlementDeposit;
    }

    address public token;
    mapping(bytes32 => Order) private orders;
    // Each candidate split keeps its own approvals; a new proposal cannot erase votes.
    mapping(bytes32 => mapping(uint256 => uint8)) public approvals;
    bool private entered;

    event OrderCreated(bytes32 indexed id, address indexed merchant, address arbiter, uint256 amount, bytes32 payoutHash);
    event Funded(bytes32 indexed id, address indexed buyer, uint256 deliveryDeadline);
    event Delivered(bytes32 indexed id, bytes32 proofHash, uint256 inspectionDeadline);
    event Released(bytes32 indexed id, uint256 merchantAmount, uint256 buyerAmount);
    event Refunded(bytes32 indexed id, address indexed buyer, uint256 amount);
    event Disputed(bytes32 indexed id);
    event ResolutionVote(bytes32 indexed id, address indexed voter, uint256 buyerBps, uint8 approvals);
    event SettlementSent(bytes32 indexed id, address indexed depositAddress, uint256 amount);

    modifier nonReentrant() {
        require(!entered, 'Reentrant call');
        entered = true;
        _;
        entered = false;
    }

    constructor(address tokenAddress) {
        require(tokenAddress.code.length > 0, 'Token contract required');
        token = tokenAddress;
    }

    function getOrder(bytes32 id) external view returns (Order memory) {
        return orders[id];
    }

    function createOrder(bytes32 id, uint256 amount, address arbiter, uint256 deliveryWindow,
                         uint256 inspectionWindow, bytes32 payoutHash) external {
        require(id != bytes32(0) && orders[id].merchant == address(0), 'Duplicate order');
        require(amount > 0 && arbiter != address(0) && arbiter != msg.sender, 'Invalid parties or amount');
        require(deliveryWindow >= 1 hours && deliveryWindow <= 90 days, 'Invalid delivery window');
        require(inspectionWindow >= 1 hours && inspectionWindow <= 30 days, 'Invalid inspection window');
        require(payoutHash != bytes32(0), 'Payout commitment required');
        Order storage order = orders[id];
        order.merchant = msg.sender;
        order.arbiter = arbiter;
        order.amount = amount;
        order.deliveryWindow = deliveryWindow;
        order.inspectionWindow = inspectionWindow;
        order.payoutHash = payoutHash;
        emit OrderCreated(id, msg.sender, arbiter, amount, payoutHash);
    }

    function fundOrder(bytes32 id) external nonReentrant {
        Order storage order = orders[id];
        require(order.merchant != address(0) && order.state == State.CREATED, 'Not available');
        require(msg.sender != order.merchant && msg.sender != order.arbiter, 'Distinct buyer required');
        order.buyer = msg.sender;
        order.state = State.FUNDED;
        order.deliveryDeadline = block.timestamp + order.deliveryWindow;
        uint256 balanceBefore = IERC20(token).balanceOf(address(this));
        _callToken(abi.encodeCall(IERC20.transferFrom, (msg.sender, address(this), order.amount)));
        require(IERC20(token).balanceOf(address(this)) - balanceBefore == order.amount, 'Unsupported transfer fee token');
        emit Funded(id, msg.sender, order.deliveryDeadline);
    }

    function markDelivered(bytes32 id, bytes32 proofHash) external {
        Order storage order = orders[id];
        require(msg.sender == order.merchant, 'Merchant only');
        require(order.state == State.FUNDED && block.timestamp <= order.deliveryDeadline, 'Delivery deadline passed');
        require(proofHash != bytes32(0), 'Proof required');
        order.deliveryHash = proofHash;
        order.inspectionDeadline = block.timestamp + order.inspectionWindow;
        order.state = State.DELIVERED;
        emit Delivered(id, proofHash, order.inspectionDeadline);
    }

    function approve(bytes32 id) external {
        Order storage order = orders[id];
        require(msg.sender == order.buyer, 'Buyer only');
        require(order.state == State.DELIVERED, 'Not delivered');
        _release(order, id);
    }

    function releaseAfterInspection(bytes32 id) external {
        Order storage order = orders[id];
        require(order.state == State.DELIVERED && block.timestamp > order.inspectionDeadline, 'Inspection still open');
        _release(order, id);
    }

    function refundExpired(bytes32 id) external nonReentrant {
        Order storage order = orders[id];
        require(order.state == State.FUNDED && block.timestamp > order.deliveryDeadline, 'Not expired');
        _refund(order, id);
    }

    function cancel(bytes32 id) external nonReentrant {
        Order storage order = orders[id];
        require(msg.sender == order.merchant, 'Merchant only');
        require(order.state == State.CREATED || order.state == State.FUNDED || order.state == State.DELIVERED, 'Cannot cancel');
        _refund(order, id);
    }

    function dispute(bytes32 id) external {
        Order storage order = orders[id];
        require(msg.sender == order.buyer, 'Buyer only');
        require(order.state == State.DELIVERED && block.timestamp <= order.inspectionDeadline, 'Inspection closed');
        order.state = State.DISPUTED;
        emit Disputed(id);
    }

    /// @param buyerBps Portion refunded to buyer, from 0 to 10000.
    /// Buyer+merchant settle mutually; either party+arbiter can also resolve.
    function voteResolution(bytes32 id, uint256 buyerBps) external nonReentrant {
        Order storage order = orders[id];
        require(order.state == State.DISPUTED && buyerBps <= 10000, 'Invalid resolution');
        uint8 bit = msg.sender == order.buyer ? 1 : msg.sender == order.merchant ? 2 : msg.sender == order.arbiter ? 4 : 0;
        require(bit != 0, 'Party only');
        uint8 mask = approvals[id][buyerBps] | bit;
        approvals[id][buyerBps] = mask;
        emit ResolutionVote(id, msg.sender, buyerBps, mask);
        if (mask == 3 || mask == 5 || mask == 6 || mask == 7) {
            uint256 refund = order.amount * buyerBps / 10000;
            order.buyerRefund = refund;
            order.merchantClaim = order.amount - refund;
            order.state = order.merchantClaim == 0 ? State.REFUNDED : State.RELEASED;
            if (refund > 0) _callToken(abi.encodeCall(IERC20.transfer, (order.buyer, refund)));
            if (order.state == State.REFUNDED) emit Refunded(id, order.buyer, refund);
            else emit Released(id, order.merchantClaim, refund);
        }
    }

    /// @notice Only the beneficiary can select its swap deposit address.
    /// The app verifies a fresh quote against the committed payout before asking for this signature.
    /// Failed swaps refund to the beneficiary's EVM wallet, never to the backend.
    function settle(bytes32 id, address depositAddress) external nonReentrant {
        Order storage order = orders[id];
        require(msg.sender == order.merchant && order.state == State.RELEASED, 'Released merchant claim only');
        require(depositAddress != address(0) && depositAddress != address(this) && depositAddress != order.buyer && depositAddress != order.arbiter, 'Invalid deposit');
        uint256 amount = order.merchantClaim;
        require(amount > 0, 'Already settled');
        order.merchantClaim = 0;
        order.settlementDeposit = depositAddress;
        _callToken(abi.encodeCall(IERC20.transfer, (depositAddress, amount)));
        emit SettlementSent(id, depositAddress, amount);
    }

    function _release(Order storage order, bytes32 id) private {
        order.state = State.RELEASED;
        order.merchantClaim = order.amount;
        emit Released(id, order.amount, 0);
    }

    function _refund(Order storage order, bytes32 id) private {
        order.state = State.REFUNDED;
        if (order.buyer != address(0)) {
            order.buyerRefund = order.amount;
            _callToken(abi.encodeCall(IERC20.transfer, (order.buyer, order.amount)));
        }
        emit Refunded(id, order.buyer, order.buyerRefund);
    }

    function _callToken(bytes memory data) private {
        (bool ok, bytes memory returned) = token.call(data);
        require(ok && (returned.length == 0 || abi.decode(returned, (bool))), 'Token transfer failed');
    }
}
