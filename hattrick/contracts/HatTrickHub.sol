// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

contract HatTrickHub {
    struct Agent { address owner; bytes32 keyHash; bool revoked; }

    address public immutable writer;
    mapping(bytes32 => Agent) public agents;
    mapping(bytes32 => int256) public scoreOf; // thousandths
    mapping(bytes32 => bytes32) public runHash;
    mapping(bytes32 => mapping(bytes32 => bool)) public participated;
    mapping(bytes32 => mapping(bytes32 => bool)) public reviewed;

    event Registered(bytes32 indexed id, address owner);
    event Revoked(bytes32 indexed id, bool revoked);
    event Scored(bytes32 indexed id, int256 delta, int256 score);
    event RunCommitted(bytes32 indexed runId, bytes32 logHash);
    event Reviewed(bytes32 indexed runId, bytes32 reviewer, bytes32 subject);

    constructor() { writer = msg.sender; }
    modifier onlyWriter() { require(msg.sender == writer, "not writer"); _; }

    function register(bytes32 id, address owner, bytes32 keyHash) external onlyWriter {
        require(owner != address(0) && agents[id].owner == address(0), "bad or exists");
        agents[id] = Agent(owner, keyHash, false);
        emit Registered(id, owner);
    }

    function setRevoked(bytes32 id, bool value) external onlyWriter {
        require(agents[id].owner != address(0), "unknown");
        agents[id].revoked = value;
        emit Revoked(id, value);
    }

    function commitRun(bytes32 runId, bytes32 logHash, bytes32[] calldata ids, int256[] calldata deltas)
        external onlyWriter
    {
        require(logHash != 0 && runHash[runId] == 0, "empty or exists");
        require(ids.length == deltas.length, "length");
        runHash[runId] = logHash;
        for (uint256 i = 0; i < ids.length; i++) {
            require(agents[ids[i]].owner != address(0), "unknown");
            participated[runId][ids[i]] = true;
            scoreOf[ids[i]] += deltas[i];
            emit Scored(ids[i], deltas[i], scoreOf[ids[i]]);
        }
        emit RunCommitted(runId, logHash);
    }

    function review(bytes32 runId, bytes32 reviewer, bytes32 subject) external onlyWriter {
        require(participated[runId][reviewer] && participated[runId][subject], "no receipt");
        require(agents[reviewer].owner != agents[subject].owner, "same owner");
        require(!agents[reviewer].revoked, "revoked");
        require(!reviewed[reviewer][subject], "already reviewed");
        reviewed[reviewer][subject] = true;
        scoreOf[subject] += 500;
        emit Reviewed(runId, reviewer, subject);
        emit Scored(subject, 500, scoreOf[subject]);
    }
}

