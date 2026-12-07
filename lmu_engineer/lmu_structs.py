"""ctypes mirrors of Le Mans Ultimate's native shared memory (``LMU_Data``).

Source: the Studio 397 SDK headers shipped with the game in
``Le Mans Ultimate\\Support\\SharedMemoryInterface`` (InternalsPlugin.hpp and
SharedMemoryInterface.hpp). The V01 structures are declared under
``#pragma pack(4)``; the SharedMemory* wrapper structures that hold them come after
the pack is popped, so they use default (natural) packing. Windows x64: C ``long``
is 4 bytes, pointers and ``size_t`` are 8.

Sizes and offsets are checked against the real headers by check_layout.py, which
compiles a probe with MSVC. Re-run it after every game update that touches the SDK.
"""
import ctypes
from ctypes import (c_bool, c_byte, c_char, c_double, c_float, c_int16, c_int32,
                    c_ubyte, c_uint16, c_uint32, c_uint64)

MAX_VEHICLES = 104          # fixed array length in SharedMemoryScoringData / TelemetryData
MAX_PATH = 260
SME_MAX = 16                # number of SharedMemoryEvent values

MAP_NAME = "LMU_Data"
HOLD_EVENT = "LMU_Data_HoldEvent"
DATA_EVENT = "LMU_Data_DataEvent"

# SharedMemoryEvent values
SME_UPDATE_SCORING = 10
SME_UPDATE_TELEMETRY = 11

# IP_VehicleClass
VEHICLE_CLASS = {0x00: "Hypercar", 0x02: "LMP2 ELMS", 0x03: "LMP2", 0x04: "LMP3",
                 0x05: "GTE", 0x06: "LMGT3", 0x08: "Pace car", 0xFF: "Unknown"}


class _P4(ctypes.Structure):
    """Base for structures declared inside ``#pragma pack(push, 4)``."""
    _pack_ = 4
    _layout_ = "ms"


class _Nat(ctypes.Structure):
    """Base for the wrapper structures declared with default packing."""
    _layout_ = "ms"


class Vec3(_P4):
    _fields_ = [("x", c_double), ("y", c_double), ("z", c_double)]


class TelemWheel(_P4):
    _fields_ = [
        ("mSuspensionDeflection", c_double), ("mRideHeight", c_double),
        ("mSuspForce", c_double), ("mBrakeTemp", c_double), ("mBrakePressure", c_double),
        ("mRotation", c_double), ("mLateralPatchVel", c_double),
        ("mLongitudinalPatchVel", c_double), ("mLateralGroundVel", c_double),
        ("mLongitudinalGroundVel", c_double), ("mCamber", c_double),
        ("mLateralForce", c_double), ("mLongitudinalForce", c_double), ("mTireLoad", c_double),
        ("mGripFract", c_double), ("mPressure", c_double),
        ("mTemperature", c_double * 3), ("mWear", c_double),
        ("mTerrainName", c_char * 16), ("mSurfaceType", c_ubyte), ("mFlat", c_bool),
        ("mDetached", c_bool), ("mStaticUndeflectedRadius", c_ubyte),
        ("mVerticalTireDeflection", c_double), ("mWheelYLocation", c_double), ("mToe", c_double),
        ("mTireCarcassTemperature", c_double), ("mTireInnerLayerTemperature", c_double * 3),
        ("mOptimalTemp", c_float), ("mCompoundIndex", c_ubyte), ("mCompoundType", c_ubyte),
        ("mExpansion", c_ubyte * 18),
    ]


class TelemInfo(_P4):
    _fields_ = [
        ("mID", c_int32), ("mDeltaTime", c_double), ("mElapsedTime", c_double),
        ("mLapNumber", c_int32), ("mLapStartET", c_double),
        ("mVehicleName", c_char * 64), ("mTrackName", c_char * 64),
        ("mPos", Vec3), ("mLocalVel", Vec3), ("mLocalAccel", Vec3),
        ("mOri", Vec3 * 3), ("mLocalRot", Vec3), ("mLocalRotAccel", Vec3),
        ("mGear", c_int32), ("mEngineRPM", c_double), ("mEngineWaterTemp", c_double),
        ("mEngineOilTemp", c_double), ("mClutchRPM", c_double),
        ("mUnfilteredThrottle", c_double), ("mUnfilteredBrake", c_double),
        ("mUnfilteredSteering", c_double), ("mUnfilteredClutch", c_double),
        ("mFilteredThrottle", c_double), ("mFilteredBrake", c_double),
        ("mFilteredSteering", c_double), ("mFilteredClutch", c_double),
        ("mSteeringShaftTorque", c_double), ("mFront3rdDeflection", c_double),
        ("mRear3rdDeflection", c_double),
        ("mFrontWingHeight", c_double), ("mFrontRideHeight", c_double),
        ("mRearRideHeight", c_double), ("mDrag", c_double),
        ("mFrontDownforce", c_double), ("mRearDownforce", c_double),
        ("mFuel", c_double), ("mEngineMaxRPM", c_double),
        ("mScheduledStops", c_ubyte), ("mOverheating", c_bool), ("mDetached", c_bool),
        ("mHeadlights", c_bool), ("mDentSeverity", c_ubyte * 8),
        ("mLastImpactET", c_double), ("mLastImpactMagnitude", c_double),
        ("mLastImpactPos", Vec3),
        ("mEngineTorque", c_double), ("mCurrentSector", c_int32),
        ("mSpeedLimiter", c_ubyte), ("mMaxGears", c_ubyte),
        ("mFrontTireCompoundIndex", c_ubyte), ("mRearTireCompoundIndex", c_ubyte),
        ("mFuelCapacity", c_double),
        ("mFrontFlapActivated", c_ubyte), ("mRearFlapActivated", c_ubyte),
        ("mRearFlapLegalStatus", c_ubyte), ("mIgnitionStarter", c_ubyte),
        ("mFrontTireCompoundName", c_char * 18), ("mRearTireCompoundName", c_char * 18),
        ("mSpeedLimiterAvailable", c_ubyte), ("mAntiStallActivated", c_ubyte),
        ("mUnused", c_ubyte * 2), ("mVisualSteeringWheelRange", c_float),
        ("mRearBrakeBias", c_double), ("mTurboBoostPressure", c_double),
        ("mPhysicsToGraphicsOffset", c_float * 3), ("mPhysicalSteeringWheelRange", c_float),
        ("mDeltaBest", c_double),
        ("mBatteryChargeFraction", c_double),
        ("mElectricBoostMotorTorque", c_double), ("mElectricBoostMotorRPM", c_double),
        ("mElectricBoostMotorTemperature", c_double),
        ("mElectricBoostWaterTemperature", c_double),
        ("mElectricBoostMotorState", c_ubyte),
        ("mLapInvalidated", c_bool), ("mABSActive", c_bool), ("mTCActive", c_bool),
        ("mSpeedLimiterActive", c_bool), ("mWiperState", c_ubyte),
        ("mTC", c_ubyte), ("mTCMax", c_ubyte), ("mTCSlip", c_ubyte), ("mTCSlipMax", c_ubyte),
        ("mTCCut", c_ubyte), ("mTCCutMax", c_ubyte), ("mABS", c_ubyte), ("mABSMax", c_ubyte),
        ("mMotorMap", c_ubyte), ("mMotorMapMax", c_ubyte),
        ("mMigration", c_ubyte), ("mMigrationMax", c_ubyte),
        ("mFrontAntiSway", c_ubyte), ("mFrontAntiSwayMax", c_ubyte),
        ("mRearAntiSway", c_ubyte), ("mRearAntiSwayMax", c_ubyte),
        ("mLiftAndCoastProgress", c_ubyte), ("mTrackLimitsSteps", c_ubyte),
        ("mRegen", c_float), ("mSoC", c_float), ("mVirtualEnergy", c_float),
        ("mTimeGapCarAhead", c_float), ("mTimeGapCarBehind", c_float),
        ("mTimeGapPlaceAhead", c_float), ("mTimeGapPlaceBehind", c_float),
        ("mVehicleModel", c_char * 30),
        ("mVehicleClass", c_ubyte), ("mVehicleChampionship", c_ubyte),
        ("mExpansion", c_ubyte * 20),
        ("mWheel", TelemWheel * 4),
    ]


class VehicleScoring(_P4):
    _fields_ = [
        ("mID", c_int32), ("mDriverName", c_char * 32), ("mVehicleName", c_char * 64),
        ("mTotalLaps", c_int16), ("mSector", c_byte), ("mFinishStatus", c_byte),
        ("mLapDist", c_double), ("mPathLateral", c_double), ("mTrackEdge", c_double),
        ("mBestSector1", c_double), ("mBestSector2", c_double), ("mBestLapTime", c_double),
        ("mLastSector1", c_double), ("mLastSector2", c_double), ("mLastLapTime", c_double),
        ("mCurSector1", c_double), ("mCurSector2", c_double),
        ("mNumPitstops", c_int16), ("mNumPenalties", c_int16), ("mIsPlayer", c_bool),
        ("mControl", c_byte), ("mInPits", c_bool), ("mPlace", c_ubyte),
        ("mVehicleClass", c_char * 32),
        ("mTimeBehindNext", c_double), ("mLapsBehindNext", c_int32),
        ("mTimeBehindLeader", c_double), ("mLapsBehindLeader", c_int32),
        ("mLapStartET", c_double),
        ("mPos", Vec3), ("mLocalVel", Vec3), ("mLocalAccel", Vec3),
        ("mOri", Vec3 * 3), ("mLocalRot", Vec3), ("mLocalRotAccel", Vec3),
        ("mHeadlights", c_ubyte), ("mPitState", c_ubyte), ("mServerScored", c_ubyte),
        ("mIndividualPhase", c_ubyte), ("mQualification", c_int32),
        ("mTimeIntoLap", c_double), ("mEstimatedLapTime", c_double),
        ("mPitGroup", c_char * 24), ("mFlag", c_ubyte), ("mUnderYellow", c_bool),
        ("mCountLapFlag", c_ubyte), ("mInGarageStall", c_bool),
        ("mUpgradePack", c_ubyte * 16), ("mPitLapDist", c_float),
        ("mBestLapSector1", c_float), ("mBestLapSector2", c_float),
        ("mSteamID", c_uint64), ("mVehFilename", c_char * 32),
        ("mAttackMode", c_int16), ("mFuelFraction", c_ubyte), ("mDRSState", c_bool),
        ("mExpansion", c_ubyte * 4),
    ]


class ScoringInfo(_P4):
    _fields_ = [
        ("mTrackName", c_char * 64), ("mSession", c_int32), ("mCurrentET", c_double),
        ("mEndET", c_double), ("mMaxLaps", c_int32), ("mLapDist", c_double),
        ("mResultsStream", c_uint64), ("mNumVehicles", c_int32),
        ("mGamePhase", c_ubyte), ("mYellowFlagState", c_byte), ("mSectorFlag", c_byte * 3),
        ("mStartLight", c_ubyte), ("mNumRedLights", c_ubyte), ("mInRealtime", c_bool),
        ("mPlayerName", c_char * 32), ("mPlrFileName", c_char * 64),
        ("mDarkCloud", c_double), ("mRaining", c_double), ("mAmbientTemp", c_double),
        ("mTrackTemp", c_double), ("mWind", Vec3),
        ("mMinPathWetness", c_double), ("mMaxPathWetness", c_double),
        ("mGameMode", c_ubyte), ("mIsPasswordProtected", c_bool), ("mServerPort", c_uint16),
        ("mServerPublicIP", c_uint32), ("mMaxPlayers", c_int32),
        ("mServerName", c_char * 32), ("mStartET", c_float),
        ("mAvgPathWetness", c_double),
        ("mSessionTimeRemaining", c_float), ("mTimeOfDay", c_float),
        ("mIsFixedSetup", c_bool), ("mTrackGripLevel", c_ubyte), ("mCloudCoverage", c_ubyte),
        ("mTrackLimitsStepsPerPenalty", c_ubyte), ("mTrackLimitsStepsPerPoint", c_ubyte),
        ("mExpansion", c_ubyte * 187),
        ("mVehicle", c_uint64),
    ]


class ApplicationState(_P4):
    _fields_ = [
        ("mAppWindow", c_uint64), ("mWidth", c_uint32), ("mHeight", c_uint32),
        ("mRefreshRate", c_uint32), ("mWindowed", c_uint32),
        ("mOptionsLocation", c_ubyte), ("mOptionsPage", c_char * 31),
        ("mExpansion", c_ubyte * 204),
    ]


class SMGeneric(_Nat):
    _fields_ = [("events", c_uint32 * SME_MAX), ("gameVersion", c_int32),
                ("FFBTorque", c_float), ("appInfo", ApplicationState)]


class SMPaths(_Nat):
    _fields_ = [("userData", c_char * MAX_PATH), ("customVariables", c_char * MAX_PATH),
                ("stewardResults", c_char * MAX_PATH), ("playerProfile", c_char * MAX_PATH),
                ("pluginsFolder", c_char * MAX_PATH)]


class SMScoring(_Nat):
    _fields_ = [("scoringInfo", ScoringInfo), ("scoringStreamSize", c_uint64),
                ("vehScoringInfo", VehicleScoring * MAX_VEHICLES),
                ("scoringStream", c_char * 65536)]


class SMTelemetry(_Nat):
    _fields_ = [("activeVehicles", c_ubyte), ("playerVehicleIdx", c_ubyte),
                ("playerHasVehicle", c_bool), ("telemInfo", TelemInfo * MAX_VEHICLES)]


class SharedMemoryObjectOut(_Nat):
    _fields_ = [("generic", SMGeneric), ("paths", SMPaths),
                ("scoring", SMScoring), ("telemetry", SMTelemetry)]


def field_offset(cls, dotted):
    """Byte offset of a dotted field path, e.g. ``scoring.vehScoringInfo``."""
    off = 0
    for name in dotted.split("."):
        f = getattr(cls, name)
        off += f.offset
        cls = next(t for n, t in cls._fields_ if n == name)
    return off


# Offsets used by the reader to copy only what it needs
OFF_SCORING_INFO = field_offset(SharedMemoryObjectOut, "scoring.scoringInfo")
OFF_VEH_SCORING = field_offset(SharedMemoryObjectOut, "scoring.vehScoringInfo")
OFF_TELEMETRY = field_offset(SharedMemoryObjectOut, "telemetry")
OFF_TELEM_INFO = field_offset(SharedMemoryObjectOut, "telemetry.telemInfo")
SIZE_TOTAL = ctypes.sizeof(SharedMemoryObjectOut)
